"""FUSE3 virtual filesystem implementation (mfusepy 3.2.0 / libfuse3.so.4)."""

from __future__ import annotations

import errno
import os
import stat
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

from mfusepy import FuseOSError, Operations

from ..core.paths import sanitize_filename, sha256_file
from ..core.service import TeleDriveService

_TEMP_PREFIXES = (".goutputstream-", ".~lock.", ".Trash", ".fuse_hidden", "._")
_TEMP_SUFFIXES = (".swp", ".swx", ".tmp", ".crdownload", ".part")
_IGNORED_EXACT = {".DS_Store", ".xdg-volume-info", "autorun.inf", "Thumbs.db"}


def is_temp_name(name: str) -> bool:
    return name in _IGNORED_EXACT or name.startswith(_TEMP_PREFIXES) or name.endswith(_TEMP_SUFFIXES)


@dataclass
class _OpenHandle:
    fh: int
    fd: int
    path: str
    mode: str  # read | write_staged | write_temp
    file_id: Optional[str] = None
    job_id: Optional[str] = None
    staging_path: Optional[Path] = None
    virtual_dir: str = ""
    filename: str = ""
    is_temp: bool = False


class TeleDriveFS(Operations):
    """Safe POSIX FUSE3 layer over TeleDriveService (nanosecond timestamps enabled)."""

    use_ns = True

    def __init__(self, service: TeleDriveService) -> None:
        self.service = service
        self._uid = os.getuid()
        self._gid = os.getgid()
        self._lock = threading.RLock()
        self._next_fh = 1
        self._handles: Dict[int, _OpenHandle] = {}
        self._temp_files: Dict[str, Dict[str, Any]] = {}
        self._mount_time_ns = time.time_ns()

    def init(self, path: str) -> None:
        self.service.state.set_status("mount_state", "mounted")
        self.service.state.set_status("pid", str(os.getpid()))
        self.service.start_worker()
        self.service.logger.info("TeleDrive FUSE3 initialized at %s", self.service.config.mount_path)

    def destroy(self, path: str) -> None:
        self.service.stop_worker()
        with self._lock:
            for h in list(self._handles.values()):
                try:
                    os.close(h.fd)
                except OSError:
                    pass
                if h.file_id:
                    self.service.release_reader(h.file_id)
            self._handles.clear()
        self.service.state.set_status("mount_state", "unmounted")
        self.service.logger.info("TeleDrive FUSE3 destroyed cleanly")

    def _split(self, path: str) -> tuple[str, str]:
        clean = path.strip("/")
        if not clean:
            return "", ""
        if "/" not in clean:
            return "", clean
        return clean.rsplit("/", 1)

    def _dir_stat(self, mtime_ns: int) -> Dict[str, Any]:
        ts = int(mtime_ns)
        return {
            "st_mode": stat.S_IFDIR | 0o700, "st_nlink": 2, "st_size": 4096,
            "st_uid": self._uid, "st_gid": self._gid,
            "st_atime": ts, "st_mtime": ts, "st_ctime": ts,
        }

    def _file_stat(self, size: int, mtime_ns: int, readonly: bool = False) -> Dict[str, Any]:
        perms = 0o400 if readonly else 0o600
        ts = int(mtime_ns)
        return {
            "st_mode": stat.S_IFREG | perms, "st_nlink": 1, "st_size": int(size),
            "st_uid": self._uid, "st_gid": self._gid,
            "st_atime": ts, "st_mtime": ts, "st_ctime": ts,
        }

    def getattr(self, path: str, fh: Optional[int] = None) -> Dict[str, Any]:
        if fh is not None:
            with self._lock:
                h = self._handles.get(fh)
            if h:
                try:
                    st = os.fstat(h.fd)
                    return self._file_stat(st.st_size, st.st_mtime_ns, readonly=(h.mode == "read"))
                except OSError:
                    pass
        clean = path.strip("/")
        if clean == "":
            return self._dir_stat(self._mount_time_ns)
        with self._lock:
            tf = self._temp_files.get(clean)
        if tf:
            p = Path(tf["staging_path"])
            if p.exists():
                st = p.stat()
                return self._file_stat(st.st_size, st.st_mtime_ns)
            return self._file_stat(0, int(tf["mtime_ns"]))
        entry = self.service.lookup(clean)
        if not entry:
            raise FuseOSError(errno.ENOENT)
        entry_ns = int(round(entry.mtime * 1_000_000_000))
        if entry.is_dir:
            return self._dir_stat(entry_ns)
        ro = entry.source in ("remote", "cached", "uploading", "needs_verification")
        return self._file_stat(entry.size_bytes, entry_ns, readonly=ro)

    def readdir(self, path: str, fh: int) -> List[str]:
        clean = path.strip("/")
        names = [".", ".."]
        try:
            entries = self.service.list_dir(clean)
        except FileNotFoundError as exc:
            raise FuseOSError(errno.ENOENT) from exc
        names.extend(e.name for e in entries)
        with self._lock:
            for tpath in self._temp_files:
                parent, name = self._split(tpath)
                if parent == clean and name not in names:
                    names.append(name)
        return names

    def statfs(self, path: str) -> Dict[str, int]:
        st = os.statvfs(self.service.config.staging_path)
        return {
            "f_bsize": st.f_bsize, "f_frsize": st.f_frsize,
            "f_blocks": st.f_blocks, "f_bfree": st.f_bfree, "f_bavail": st.f_bavail,
            "f_files": st.f_files, "f_ffree": st.f_ffree, "f_favail": st.f_favail,
            "f_flag": st.f_flag, "f_namemax": 255,
        }

    def access(self, path: str, amode: int) -> int:
        self.getattr(path)
        return 0

    def mkdir(self, path: str, mode: int) -> int:
        try:
            self.service.create_folder(path)
        except FileExistsError as exc:
            raise FuseOSError(errno.EEXIST) from exc
        except PermissionError as exc:
            raise FuseOSError(errno.EACCES) from exc
        except ValueError as exc:
            raise FuseOSError(errno.EINVAL) from exc
        return 0

    def rmdir(self, path: str) -> int:
        try:
            self.service.remove_folder(path)
        except FileNotFoundError as exc:
            raise FuseOSError(errno.ENOENT) from exc
        except PermissionError as exc:
            raise FuseOSError(errno.EACCES) from exc
        except OSError as exc:
            raise FuseOSError(exc.errno or errno.EIO) from exc
        return 0

    def _alloc_fh(self) -> int:
        fh = self._next_fh
        self._next_fh += 1
        return fh

    def create(self, path: str, mode: int, fi: Any = None) -> int:
        clean = path.strip("/")
        vdir, fname = self._split(clean)
        if not vdir:
            raise FuseOSError(errno.EACCES)
        parent = self.service.lookup(vdir)
        if not parent or not parent.is_dir:
            raise FuseOSError(errno.ENOENT)
        if not fname or fname in (".", "..") or "\x00" in fname:
            raise FuseOSError(errno.EINVAL)
        safe_fname = sanitize_filename(fname)
        job_id, staging = self.service.allocate_staging_path()
        fd = os.open(staging, os.O_CREAT | os.O_RDWR | os.O_TRUNC, 0o600)
        is_temp = is_temp_name(fname) or is_temp_name(safe_fname)
        with self._lock:
            fh = self._alloc_fh()
            self._handles[fh] = _OpenHandle(
                fh=fh, fd=fd, path=clean,
                mode="write_temp" if is_temp else "write_staged",
                job_id=job_id, staging_path=staging, virtual_dir=vdir,
                filename=safe_fname, is_temp=is_temp,
            )
            self._temp_files[clean] = {
                "job_id": job_id, "staging_path": str(staging),
                "virtual_dir": vdir, "filename": safe_fname,
                "mtime_ns": time.time_ns(), "is_temp": is_temp,
            }
        return fh

    def open(self, path: str, flags: int) -> int:
        clean = path.strip("/")
        accmode = flags & os.O_ACCMODE
        is_write = accmode in (os.O_WRONLY, os.O_RDWR)

        with self._lock:
            tf = self._temp_files.get(clean)
        if tf:
            staging = Path(tf["staging_path"])
            open_flags = (os.O_RDWR | os.O_CREAT) if is_write else os.O_RDONLY
            fd = os.open(staging, open_flags, 0o600)
            with self._lock:
                fh = self._alloc_fh()
                mode = "write_temp" if tf.get("is_temp") else ("write_staged" if is_write else "read")
                self._handles[fh] = _OpenHandle(
                    fh=fh, fd=fd, path=clean, mode=mode, job_id=tf["job_id"],
                    staging_path=staging, virtual_dir=tf["virtual_dir"],
                    filename=tf["filename"], is_temp=bool(tf.get("is_temp")),
                )
            return fh

        entry = self.service.lookup(clean)
        if not entry:
            raise FuseOSError(errno.ENOENT)
        if entry.is_dir:
            raise FuseOSError(errno.EISDIR)

        if entry.job_id and entry.local_path and Path(entry.local_path).is_file():
            # SAFETY: refuse modifying a file while it is actively uploading or awaiting verification!
            if is_write and entry.source in ("uploading", "needs_verification"):
                raise FuseOSError(errno.ETXTBSY)
            staging = Path(entry.local_path)
            fd = os.open(staging, os.O_RDWR if is_write else os.O_RDONLY)
            with self._lock:
                fh = self._alloc_fh()
                self._handles[fh] = _OpenHandle(
                    fh=fh, fd=fd, path=clean,
                    mode="write_staged" if is_write else "read",
                    job_id=entry.job_id, staging_path=staging,
                    virtual_dir=entry.virtual_dir, filename=entry.name,
                )
            return fh

        if is_write:
            raise FuseOSError(errno.EROFS)
        if not entry.file_id:
            raise FuseOSError(errno.EIO)

        try:
            local_path = self.service.ensure_local_copy(entry.file_id)
        except ConnectionError as exc:
            self.service.notifier.send("TeleDrive Offline", f"Cannot open '{entry.name}' — not cached.")
            raise FuseOSError(errno.ENETUNREACH) from exc
        except FileNotFoundError as exc:
            raise FuseOSError(errno.ENOENT) from exc
        except Exception as exc:
            self.service.logger.error("Download failed on open '%s': %s", clean, exc)
            raise FuseOSError(errno.EIO) from exc

        self.service.acquire_reader(entry.file_id)
        try:
            fd = os.open(local_path, os.O_RDONLY)
        except OSError as exc:
            self.service.release_reader(entry.file_id)
            raise FuseOSError(exc.errno or errno.EIO) from exc

        with self._lock:
            fh = self._alloc_fh()
            self._handles[fh] = _OpenHandle(
                fh=fh, fd=fd, path=clean, mode="read", file_id=entry.file_id,
                virtual_dir=entry.virtual_dir, filename=entry.name,
            )
        return fh

    def read(self, path: str, size: int, offset: int, fh: int) -> bytes:
        with self._lock:
            h = self._handles.get(fh)
        if not h:
            raise FuseOSError(errno.EBADF)
        try:
            return os.pread(h.fd, size, offset)
        except OSError as exc:
            raise FuseOSError(exc.errno or errno.EIO) from exc

    def write(self, path: str, data: bytes, offset: int, fh: int) -> int:
        with self._lock:
            h = self._handles.get(fh)
        if not h or h.mode == "read":
            raise FuseOSError(errno.EBADF)
        try:
            return os.pwrite(h.fd, data, offset)
        except OSError as exc:
            raise FuseOSError(exc.errno or errno.EIO) from exc

    def truncate(self, path: str, length: int, fh: Optional[int] = None) -> int:
        if fh is not None:
            with self._lock:
                h = self._handles.get(fh)
            if h and h.mode != "read":
                os.ftruncate(h.fd, length)
                return 0
        clean = path.strip("/")
        with self._lock:
            tf = self._temp_files.get(clean)
        if tf:
            os.truncate(tf["staging_path"], length)
            return 0
        raise FuseOSError(errno.EROFS)

    def flush(self, path: str, fh: int) -> int:
        with self._lock:
            h = self._handles.get(fh)
        if h and h.mode != "read":
            try:
                os.fsync(h.fd)
            except OSError:
                pass
        return 0

    def release(self, path: str, fh: int) -> int:
        with self._lock:
            h = self._handles.pop(fh, None)
        if not h:
            return 0
        try:
            os.close(h.fd)
        except OSError:
            pass
        if h.file_id:
            self.service.release_reader(h.file_id)
            return 0
        if h.mode == "write_staged" and h.staging_path and h.job_id:
            try:
                if h.staging_path.is_file() and h.staging_path.stat().st_size > 0:
                    existing = self.service.state.get_job(h.job_id)
                    if not existing:
                        self.service.enqueue_upload(h.job_id, h.staging_path, h.virtual_dir, h.filename)
                    elif existing.state == "queued":
                        sz = h.staging_path.stat().st_size
                        sha = sha256_file(h.staging_path)
                        self.service.state.update_job(
                            h.job_id, size_bytes=sz, sha256=sha,
                            upload_marker=f"[teledrive:{h.job_id} | sha256:{sha[:16]}]",
                        )
                        self.service.invalidate_dir_cache()
                elif h.staging_path.is_file() and h.staging_path.stat().st_size == 0:
                    h.staging_path.unlink(missing_ok=True)
            finally:
                with self._lock:
                    cur = self._temp_files.get(h.path)
                    if cur and cur.get("job_id") == h.job_id:
                        self._temp_files.pop(h.path, None)
        return 0

    def rename(self, old: str, new: str) -> int:
        old_clean = old.strip("/")
        new_clean = new.strip("/")
        new_dir, raw_new_name = self._split(new_clean)
        if not new_dir:
            raise FuseOSError(errno.EACCES)
        new_name = sanitize_filename(raw_new_name)

        with self._lock:
            tf = self._temp_files.pop(old_clean, None)
        if tf:
            staging = Path(tf["staging_path"])
            if is_temp_name(new_name):
                with self._lock:
                    self._temp_files[new_clean] = {**tf, "virtual_dir": new_dir, "filename": new_name}
                return 0
            if staging.is_file() and staging.stat().st_size > 0:
                self.service.enqueue_upload(tf["job_id"], staging, new_dir, new_name)
            elif staging.is_file():
                staging.unlink(missing_ok=True)
            return 0

        try:
            self.service.rename_entry(old_clean, f"{new_dir}/{new_name}")
        except FileNotFoundError as exc:
            raise FuseOSError(errno.ENOENT) from exc
        except PermissionError as exc:
            raise FuseOSError(errno.EACCES) from exc
        except OSError as exc:
            raise FuseOSError(exc.errno or errno.EIO) from exc
        return 0

    def unlink(self, path: str) -> int:
        clean = path.strip("/")
        with self._lock:
            tf = self._temp_files.pop(clean, None)
        if tf:
            Path(tf["staging_path"]).unlink(missing_ok=True)
            return 0
        entry = self.service.lookup(clean)
        if not entry:
            raise FuseOSError(errno.ENOENT)
        if entry.job_id and entry.source == "queued":
            self.service.state.update_job(entry.job_id, state="cancelled")
            self.service.invalidate_dir_cache()
            if entry.local_path:
                Path(entry.local_path).unlink(missing_ok=True)
            return 0
        raise FuseOSError(errno.EACCES)

    def chmod(self, path: str, mode: int) -> int:
        return 0

    def chown(self, path: str, uid: int, gid: int) -> int:
        return 0

    def utimens(self, path: str, times: Optional[tuple[int, int]] = None) -> int:
        if times is None:
            now_ns = time.time_ns()
            atime_ns, mtime_ns = now_ns, now_ns
        else:
            atime_ns, mtime_ns = int(times[0]), int(times[1])
        clean = path.strip("/")
        with self._lock:
            tf = self._temp_files.get(clean)
        if tf:
            p = Path(tf["staging_path"])
            if p.exists():
                try:
                    os.utime(p, ns=(atime_ns, mtime_ns))
                except OSError:
                    pass
            with self._lock:
                if clean in self._temp_files:
                    self._temp_files[clean]["mtime_ns"] = mtime_ns
            return 0
        entry = self.service.lookup(clean)
        if entry and entry.job_id and entry.source == "queued" and entry.local_path:
            p = Path(entry.local_path)
            if p.exists():
                try:
                    os.utime(p, ns=(atime_ns, mtime_ns))
                except OSError:
                    pass
        return 0

    def setxattr(self, path: str, name: str, value: bytes, options: int, position: int = 0) -> int:
        return 0

    def getxattr(self, path: str, name: str, position: int = 0) -> bytes:
        raise FuseOSError(errno.ENODATA)

    def listxattr(self, path: str) -> List[str]:
        return []
