"""Constant Linux SSH helper; all untrusted inputs travel over stdin."""
import shlex

HELPER = r'''
import base64, ctypes, fcntl, hashlib, json, os, re, stat, sys

MAXIMUM = 134217728
BLOCK = 524288

def check(ok, error="DENIED"):
    if not ok:
        raise ValueError(error)

def visible(name):
    return (re.fullmatch(r"[A-Za-z0-9_\u4e00-\u9fff][A-Za-z0-9_.\u4e00-\u9fff-]{0,127}", name)
            and len(name.encode()) <= 240)

def directory(folder):
    check(re.fullmatch(r"/srv/exchange/[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}", folder))
    flags = os.O_DIRECTORY | os.O_NOFOLLOW | os.O_RDONLY
    root = os.open("/", flags)
    for part in folder.split("/")[1:]:
        st = os.fstat(root)
        check(st.st_uid == 0 and not st.st_mode & 0o022, "DIRECTORY")
        child = os.open(part, flags, dir_fd=root)
        os.close(root)
        root = child
    st = os.fstat(root)
    check(st.st_uid == os.geteuid() and stat.S_IMODE(st.st_mode) == 0o700, "DIRECTORY")
    fcntl.flock(root, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return root

def allowed(st):
    return (stat.S_ISREG(st.st_mode) and st.st_nlink == 1 and st.st_uid == os.geteuid()
            and stat.S_IMODE(st.st_mode) in (0o400, 0o600) and st.st_size <= MAXIMUM)

def listing(root, page):
    files = []
    with os.scandir(root) as entries:
        for index, e in enumerate(entries):
            check(index < 4096, "FULL")
            if visible(e.name):
                st = e.stat(follow_symlinks=False)
                if allowed(st):
                    files.append(dict(name=e.name, size=st.st_size))
    files.sort(key=lambda i:i["name"])
    return dict(entries=files[(page-1)*20:page*20], total=len(files))

def stamp(st):
    return hashlib.sha256(str((st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns, st.st_ctime_ns)).encode()).hexdigest()

def openfile(root, name, flags):
    st = os.stat(name, dir_fd=root, follow_symlinks=False)
    check(allowed(st))
    fd = os.open(name, flags | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=root)
    after = os.fstat(fd)
    check(allowed(after) and stamp(st) == stamp(after), "CHANGED")
    return fd, after

def digest(fd, st):
    h = hashlib.sha256()
    remaining = st.st_size
    while remaining:
        block = os.read(fd, min(remaining, BLOCK))
        check(block, "CHANGED")
        remaining -= len(block)
        h.update(block)
    check(stamp(os.fstat(fd)) == stamp(st), "CHANGED")
    return h.hexdigest()

def read(root, name, op):
    fd, st = openfile(root, name, os.O_RDONLY)
    if op["action"] == "stat":
        return dict(size=st.st_size, stamp=stamp(st), digest=digest(fd, st))
    offset = op["offset"]
    check(stamp(st) == op["stamp"] and 0 <= offset < st.st_size, "CHANGED")
    data = os.pread(fd, BLOCK, offset)
    check(len(data) == min(BLOCK, st.st_size-offset) and stamp(os.fstat(fd)) == stamp(st), "CHANGED")
    return dict(offset=offset+len(data), stamp=stamp(st), data=base64.b64encode(data).decode("ascii"))

def status(root, tmp, op):
    try:
        fd, st = openfile(root, tmp, os.O_RDONLY)
    except FileNotFoundError:
        return dict(offset=0, stamp="new", digest=hashlib.sha256(b"").hexdigest())
    check(st.st_size <= op["size"], "CHANGED")
    return dict(offset=st.st_size, stamp=stamp(st), digest=digest(fd, st))

def append(fd, st, op):
    data = base64.b64decode(op["data"], validate=True)
    check(st.st_size == op["offset"] and 0 < len(data) <= BLOCK and st.st_size + len(data) <= op["size"], "CHANGED")
    check(hashlib.sha256(data).hexdigest() == op["chunk"], "CHANGED")
    check(os.write(fd, data) == len(data), "CHANGED")
    os.fsync(fd)
    after = os.fstat(fd)
    check(allowed(after) and after.st_size == st.st_size + len(data), "CHANGED")
    return dict(offset=after.st_size, stamp=stamp(after))

def publish(root, tmp, name, fd, st, op):
    check(st.st_size == op["size"] and digest(fd, st) == op["digest"], "CHANGED")
    os.fsync(fd)
    check(stamp(os.stat(tmp, dir_fd=root, follow_symlinks=False)) == stamp(st), "CHANGED")
    rename = ctypes.CDLL(None, use_errno=True).renameat2
    if rename(root, tmp.encode(), root, name.encode(), 1) != 0:
        raise OSError(ctypes.get_errno(), "RENAME")
    os.fsync(root)
    final, verified = openfile(root, name, os.O_RDONLY)
    check((st.st_dev, st.st_ino) == (verified.st_dev, verified.st_ino), "CHANGED")
    check(digest(final, verified) == op["digest"], "CHANGED")
    return dict(offset=verified.st_size, digest=op["digest"], complete=True)

def upload(root, name, op):
    check(re.fullmatch(r"[a-f0-9]{64}", op["stage"]) and 0 <= op["size"] <= MAXIMUM)
    tmp = ".ops-" + op["stage"] + ".part"
    try:
        dest, old = openfile(root, name, os.O_RDONLY)
    except FileNotFoundError:
        dest = None
    if dest is not None:
        check(op["action"] == "status" and old.st_size == op["size"] and digest(dest, old) == op["digest"], "EXISTS")
        return dict(offset=old.st_size, digest=op["digest"], complete=True)
    if op["action"] == "status":
        return status(root, tmp, op)
    if op["stamp"] == "new":
        check(op.get("offset", 0) == 0)
        fd = os.open(tmp, os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_RDWR, 0o600, dir_fd=root)
        os.fchmod(fd, 0o600)
        os.fsync(root)
        st = os.fstat(fd)
    else:
        fd, st = openfile(root, tmp, os.O_RDWR | os.O_APPEND)
        check(stamp(st) == op["stamp"], "CHANGED")
    if op["action"] == "put":
        return append(fd, st, op)
    check(op["action"] == "commit")
    return publish(root, tmp, name, fd, st, op)

def run():
    folder, op = json.loads(sys.stdin.buffer.read(702000))
    root = directory(folder)
    if op["action"] == "list":
        return listing(root, op["page"])
    check(visible(op["name"]))
    if op["action"] in ("stat", "get"):
        return read(root, op["name"], op)
    return upload(root, op["name"], op)

try:
    print(json.dumps(run(), separators=(",",":")))
except (FileExistsError, BlockingIOError):
    print("CONFLICT")
except FileNotFoundError:
    print("MISSING")
except ValueError as e:
    print(str(e) if str(e) in ("DIRECTORY", "FULL", "CHANGED", "EXISTS") else "DENIED")
except (OSError, KeyError, TypeError, AttributeError):
    print("DENIED")
'''
COMMAND = "/usr/bin/python3 -I -B -c " + shlex.quote(HELPER)
