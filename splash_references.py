"""Download the original wow-fishing-forever reference set into a local cache."""

import hashlib
from pathlib import Path
import tempfile
import time
from http.client import HTTPException
from urllib.request import urlopen


_UPSTREAM = (
    "https://raw.githubusercontent.com/rsamf/wow-fishing-forever/"
    "b1b88a35c9d2446806e1c8e2bbce3db85844f1c2/src/wowfish/assets/clips/"
)
# Exact sizes and Git blob IDs from the pinned upstream commit.
_CLIPS = (
    ("fishbite.wav", 95850, "ddedbf51d2c8f887e7a6fb5790c8b16913b60c3d"),
    ("fishingbobber_1.wav", 154106, "fc95d9668f4e82195fe7f794c61df0ac520750e5"),
    ("fishingbobber_2.wav", 139478, "f0fe06bad174bb023f7b7de3b5182f123626892b"),
    ("fishingbobber_3.wav", 133708, "c0820a81d2e435f89afee6b079e1805e16393154"),
)


def _matches(data, size, oid):
    if len(data) != size:
        return False
    git_object = f"blob {size}\0".encode("ascii") + data
    return hashlib.sha1(git_object, usedforsecurity=False).hexdigest() == oid


def _download(name, size, check_cancel):
    deadline = time.monotonic() + 15
    with urlopen(_UPSTREAM + name, timeout=5) as response:
        data = bytearray()
        while len(data) <= size:
            check_cancel()
            if time.monotonic() >= deadline:
                raise TimeoutError("download took too long")
            chunk = response.read1(min(16384, size + 1 - len(data)))
            if not chunk:
                break
            data.extend(chunk)
        return bytes(data)


def original_splash_clips(folder, check_cancel=lambda: None):
    """Return all four checked paths, downloading only missing or damaged files."""
    folder = Path(folder)
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise RuntimeError(f"Could not open the splash clip cache: {error}") from error
    paths = []
    for name, size, oid in _CLIPS:
        check_cancel()
        path = folder / name
        try:
            with path.open("rb") as cached:
                data = cached.read(size + 1)
        except FileNotFoundError:
            data = b""
        except OSError as error:
            raise RuntimeError(f"Could not read the cached splash clip {name}: {error}") from error

        if not _matches(data, size, oid):
            try:
                data = _download(name, size, check_cancel)
            except (OSError, HTTPException) as error:
                raise RuntimeError(f"Could not get the original splash clips from GitHub: {error}") from error
            if not _matches(data, size, oid):
                raise RuntimeError(f"Downloaded splash clip {name} did not match the upstream file.")
            check_cancel()
            pending = None
            try:
                with tempfile.NamedTemporaryFile(dir=folder, delete=False) as handle:
                    pending = Path(handle.name)
                    handle.write(data)
                pending.replace(path)
            except OSError as error:
                raise RuntimeError(f"Could not save the splash clip {name}: {error}") from error
            finally:
                if pending is not None:
                    pending.unlink(missing_ok=True)
        paths.append(path)
    return tuple(paths)
