"""Landlock (Linux ≥ 5.13, no privileges needed): a run restricts itself, before the
strategy code is loaded, to its private folder (read and write) and to what Python needs to
run (read only). The job folder - uncut data, request.json, the other runs' results - is then
out of reach even though the run has the cage's own user id.

Where Landlock is missing (old kernel, a seccomp profile without its syscalls) the run goes on
without it: :func:`available` tells, the cage says so at start."""

import ctypes
import os
import sys
from pathlib import Path

_CREATE, _ADD_RULE, _RESTRICT = 444, 445, 446  # same numbers on x86_64 and aarch64
_VERSION = 1 << 0  # LANDLOCK_CREATE_RULESET_VERSION
_PATH_BENEATH = 1
_NO_NEW_PRIVS = 38

EXECUTE, WRITE_FILE, READ_FILE, READ_DIR = 1 << 0, 1 << 1, 1 << 2, 1 << 3
ABI1_ALL = (1 << 13) - 1  # execute ... make_sym
REFER, TRUNCATE = 1 << 13, 1 << 14
READ = EXECUTE | READ_FILE | READ_DIR
FILE_RIGHTS = EXECUTE | WRITE_FILE | READ_FILE | TRUNCATE


class _Ruleset(ctypes.Structure):
    _fields_ = [("handled_access_fs", ctypes.c_uint64)]


class _PathBeneath(ctypes.Structure):
    _pack_ = 1
    _fields_ = [("allowed_access", ctypes.c_uint64), ("parent_fd", ctypes.c_int32)]


def _libc():
    return ctypes.CDLL(None, use_errno=True)


def abi() -> int:
    """The Landlock ABI version of this kernel (0: none)."""
    try:
        v = _libc().syscall(_CREATE, None, ctypes.c_size_t(0), ctypes.c_uint32(_VERSION))
    except (OSError, AttributeError):
        return 0
    return max(int(v), 0)


def available() -> bool:
    return abi() >= 1


def _read_only_roots() -> list[str]:
    import smt_lab
    roots = {sys.prefix, sys.base_prefix, sys.exec_prefix, str(Path(smt_lab.__file__).parent),
             "/usr", "/lib", "/lib64", "/bin", "/etc", "/proc", "/sys", "/dev"}
    return sorted(r for r in roots if os.path.exists(r))


def restrict(private: Path) -> bool:
    """Allow only ``private`` (read/write) and the interpreter's files (read). True when the
    restriction is in force."""
    version = abi()
    if version < 1:
        return False
    handled = ABI1_ALL | (REFER if version >= 2 else 0) | (TRUNCATE if version >= 3 else 0)
    libc = _libc()
    attr = _Ruleset(handled)
    fd = libc.syscall(_CREATE, ctypes.byref(attr), ctypes.c_size_t(ctypes.sizeof(attr)),
                      ctypes.c_uint32(0))
    if fd < 0:
        return False
    try:
        rules = [(r, READ) for r in _read_only_roots()]
        rules += [("/dev/null", READ_FILE | WRITE_FILE), (str(private), handled)]
        for path, access in rules:
            try:
                pfd = os.open(path, os.O_PATH | os.O_CLOEXEC)
            except OSError:
                continue
            try:
                if not os.path.isdir(path):
                    access &= FILE_RIGHTS
                rule = _PathBeneath(access & handled, pfd)
                if libc.syscall(_ADD_RULE, fd, _PATH_BENEATH, ctypes.byref(rule),
                                ctypes.c_uint32(0)) != 0:
                    raise OSError(ctypes.get_errno(), f"landlock: regola su {path} rifiutata")
            finally:
                os.close(pfd)
        if libc.prctl(_NO_NEW_PRIVS, 1, 0, 0, 0) != 0:
            raise OSError(ctypes.get_errno(), "no_new_privs")
        if libc.syscall(_RESTRICT, fd, ctypes.c_uint32(0)) != 0:
            raise OSError(ctypes.get_errno(), "landlock_restrict_self")
    finally:
        os.close(fd)
    return True


__all__ = ["abi", "available", "restrict"]
