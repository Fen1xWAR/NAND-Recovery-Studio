"""Small filesystem safety primitives for local evidence processing.

Exclusive creation and identity-checked cleanup; no in-place edits.
These checks are not a sandbox against another process with write access to
the same output directory. Use a private, trusted destination.
"""
from __future__ import annotations
import os, stat
from pathlib import Path

class RecoveryError(Exception): pass
class Cancelled(RecoveryError): pass

def identity(s):
    return s.st_dev,s.st_ino

def fingerprint(s):
    return (*identity(s),s.st_size,s.st_mtime_ns,s.st_ctime_ns)

def is_reparse(s):
    return stat.S_ISLNK(s.st_mode) or bool(getattr(s,"st_file_attributes",0)&getattr(stat,"FILE_ATTRIBUTE_REPARSE_POINT",0x400))

def regular_stat(path):
    s=path.lstat()
    if not stat.S_ISREG(s.st_mode) or is_reparse(s):raise RecoveryError("Требуется обычный файл, не устройство или ссылка")
    return s

def open_regular(path):
    # O_NONBLOCK prevents a swapped-in FIFO from hanging on POSIX.
    fd=os.open(path,os.O_RDONLY|getattr(os,"O_BINARY",0)|getattr(os,"O_NOFOLLOW",0)|getattr(os,"O_NONBLOCK",0))
    try:
        s=os.fstat(fd)
        if not stat.S_ISREG(s.st_mode) or is_reparse(s):raise RecoveryError("Требуется обычный файл")
        if identity(regular_stat(path))!=identity(s):raise RecoveryError("Входной файл изменился при открытии")
        return os.fdopen(fd,"rb")
    except BaseException:
        os.close(fd);raise

def target_path(path):
    # Resolve parent only: a dangling leaf symlink must be rejected, not followed.
    p=Path(path).expanduser()
    if not p.name or p.name in (".",".."):raise RecoveryError("Требуется новое имя файла или папки")
    parent=p.parent.resolve(strict=True)
    if not parent.is_dir():raise RecoveryError("Родительская папка не существует")
    p=parent/p.name
    if os.path.lexists(p):raise RecoveryError("Выходной путь уже существует (включая ссылки)")
    return p

def new_file(path,mode="wb",buffering=-1):
    if mode not in ("wb","w+b","w"):raise ValueError("Invalid output mode")
    fd=os.open(path,os.O_CREAT|os.O_EXCL|os.O_RDWR|getattr(os,"O_BINARY",0)|getattr(os,"O_NOFOLLOW",0),0o600)
    try:
        return os.fdopen(fd,mode,buffering=buffering,**({"encoding":"utf-8"} if mode=="w" else {}))
    except BaseException:
        os.close(fd);raise

def unlink_owned(path,owned):
    if owned is None:return
    try:
        s=path.lstat()
        if stat.S_ISREG(s.st_mode) and not is_reparse(s) and identity(s)==owned:path.unlink()
    except OSError:pass

def check_directory(path,expected=None):
    s=path.lstat()
    if not stat.S_ISDIR(s.st_mode) or is_reparse(s) or (expected is not None and identity(s)!=expected):
        raise RecoveryError("Выходной каталог заменён или является ссылкой")
    return identity(s)
