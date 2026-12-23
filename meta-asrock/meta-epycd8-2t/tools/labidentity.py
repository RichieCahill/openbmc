"""Owner-only, opt-in login file for a local QEMU instance.

The password is plaintext. The signed source bundle digest prevents accidental
reuse across images, but cannot authenticate an edited file. Keep this file
outside the checkout and never include it in a firmware image or update.
"""
from contextlib import contextmanager
import json
import os
from pathlib import Path
import re
import stat


def _digest(value):
    if not isinstance(value, str) or not re.fullmatch(r'[0-9a-fA-F]{64}', value):
        raise ValueError('Expected a SHA-256 source bundle digest')
    return value.lower()


def _password(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9_-]{24}', value):
        raise ValueError('Invalid VM login password format')
    return value


@contextmanager
def _directory(path):
    # Keep a descriptor for the checked parent across all lookups. O_NOFOLLOW
    # applies to the last component only, so open each directory separately.
    if not path.name or '..' in path.parts:
        raise ValueError('Use a VM login file path without parent traversal')
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    fd = None
    try:
        fd = os.open(path.anchor or '.', flags)
        for part in path.parent.parts[bool(path.anchor):]:
            child = os.open(part, flags, dir_fd=fd)
            os.close(fd)
            fd = child
        info = os.fstat(fd)
        if info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700:
            raise ValueError('VM login directory must be owned by this user with mode 0700')
        yield fd
    except FileExistsError:
        raise FileExistsError('VM login file already exists') from None
    except OSError:
        raise ValueError('Cannot access the private VM login file or directory') from None
    finally:
        if fd is not None:
            os.close(fd)


def _check_file(info):
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o600):
        raise ValueError('VM login must be a user-owned 0600 regular file with one link')


def save(path: Path, password: str, binding: str):
    """Create a new private login file. Never overwrite an existing entry."""
    record = {'password': _password(password), 'binding': _digest(binding)}
    data = (json.dumps(record) + '\n').encode('ascii')
    with _directory(path) as directory:
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        fd = os.open(path.name, flags, 0o600, dir_fd=directory)
        with os.fdopen(fd, 'wb') as stream:
            os.fchmod(fd, 0o600)
            _check_file(os.fstat(fd))
            stream.write(data)
            stream.flush()
            os.fsync(fd)
            _check_file(os.fstat(fd))
        os.fsync(directory)


def _unique_fields(pairs):
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError('Duplicate VM login field')
    return fields


def load(path: Path, binding: str) -> str:
    """Read the login only for the corresponding verified source bundle."""
    expected = _digest(binding)
    with _directory(path) as directory:
        before = os.stat(path.name, dir_fd=directory, follow_symlinks=False)
        _check_file(before)
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_NOCTTY
        fd = os.open(path.name, flags, dir_fd=directory)
        with os.fdopen(fd, 'rb') as stream:
            info = os.fstat(fd)
            _check_file(info)
            if not os.path.samestat(before, info) or not 0 < info.st_size <= 512:
                raise ValueError('Invalid VM login file size or changed file')
            data = stream.read(513)
            after = os.fstat(fd)
            _check_file(after)
            if len(data) != info.st_size or info.st_ctime_ns != after.st_ctime_ns:
                raise ValueError('VM login file changed during read')
    try:
        record = json.loads(data.decode('ascii'), object_pairs_hook=_unique_fields)
    except ValueError:
        raise ValueError('Malformed VM login file') from None
    if not isinstance(record, dict) or set(record) != {'password', 'binding'}:
        raise ValueError('Unexpected VM login fields')
    if _digest(record['binding']) != expected:
        raise ValueError('VM login belongs to a different source bundle')
    return _password(record['password'])
