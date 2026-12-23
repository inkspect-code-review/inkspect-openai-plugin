"""Build the installable package from a fixed list of reviewed files."""
import errno
import json
import os
import re
import secrets
import stat
import sys
from contextlib import ExitStack
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
DIRECTORY_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
MAX_ZIP_NAME = 255
FILES = (".codex-plugin/plugin.json", ".mcp.json", "README.md", "LICENSE", "assets/icon.png", "skills/inkspect-reviews/SKILL.md")


def check(condition, message):
    if not condition:
        raise ValueError(message)


def check_trusted(fd, label):
    info = os.fstat(fd)
    check(info.st_uid == os.geteuid() and not info.st_mode & (stat.S_IWGRP | stat.S_IWOTH),
          f"Untrusted {label}: require build-user ownership and no group or other writes")
    # Linux POSIX ACLs are bounded by the group mode mask. Darwin extended
    # ACLs can grant write access independently, so reject them on the open fd.
    if sys.platform == "darwin":
        import ctypes

        libc = ctypes.CDLL(None, use_errno=True)
        libc.acl_get_fd_np.argtypes = [ctypes.c_int, ctypes.c_int]
        libc.acl_get_fd_np.restype = ctypes.c_void_p
        libc.acl_free.argtypes = [ctypes.c_void_p]
        acl_type_extended = 0x100  # Darwin sys/acl.h
        ctypes.set_errno(0)
        acl = libc.acl_get_fd_np(fd, acl_type_extended)
        if acl:
            libc.acl_free(acl)
            raise ValueError(f"Untrusted {label}: extended ACL present")
        check(ctypes.get_errno() == errno.ENOENT, f"Untrusted {label}: cannot verify ACL")


def read_source(root, name):
    # Open every component relative to its already-open parent. Never reopen a checked path.
    *parents, filename = name.split("/")
    with ExitStack() as stack:
        directory = root
        for part in parents:
            directory = os.open(part, DIRECTORY_FLAGS, dir_fd=directory)
            stack.callback(os.close, directory)
            check_trusted(directory, part)
        fd = os.open(filename, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=directory)
        stack.callback(os.close, fd)
        check(stat.S_ISREG(os.fstat(fd).st_mode), f"Expected a regular file: {name}")
        check_trusted(fd, name)
        with os.fdopen(fd, "rb", closefd=False) as source:
            return source.read()


def write_archive(stream, contents):
    with ZipFile(stream, "w") as archive:
        for name, data in contents.items():
            archive.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)
    stream.seek(0)
    with ZipFile(stream) as archive:
        check(archive.namelist() == list(FILES) and archive.testzip() is None, "Invalid ZIP")
        for name, data in contents.items():
            check(archive.read(name) == data, "ZIP content changed")


def publish(root, filename, contents):
    # This single-threaded CLI sets a private creation mask for mkdir only.
    # Never chmod an existing path, which could belong to a different build.
    previous = os.umask(0o077)
    try:
        os.mkdir("dist", mode=0o700, dir_fd=root)
    except FileExistsError:
        pass
    finally:
        os.umask(previous)
    # Keep creation, cleanup and replacement relative to the same real directory.
    directory = os.open("dist", DIRECTORY_FLAGS, dir_fd=root)
    try:
        check_trusted(directory, "dist")
        limit = os.fpathconf(directory, "PC_NAME_MAX")
        check(limit == -1 or len(os.fsencode(filename)) <= limit,
              "ZIP filename exceeds the output directory limit")
        try:
            existing = os.stat(filename, dir_fd=directory, follow_symlinks=False)
        except FileNotFoundError:
            pass
        else:
            check(stat.S_ISREG(existing.st_mode), "Expected a regular ZIP file")
        temporary = "." + secrets.token_hex(16)[:len(filename) - 1]
        flags = os.O_RDWR | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW
        fd = os.open(temporary, flags, 0o600, dir_fd=directory)
        try:
            with os.fdopen(fd, "w+b") as stream:
                os.fchmod(stream.fileno(), 0o600)
                write_archive(stream, contents)
            os.replace(temporary, filename, src_dir_fd=directory, dst_dir_fd=directory)
        except BaseException:
            os.unlink(temporary, dir_fd=directory)
            raise
    finally:
        os.close(directory)


def validate(contents):
    manifest = json.loads(contents[".codex-plugin/plugin.json"])
    check(manifest.get("license") == "MIT" and contents["LICENSE"].startswith(b"MIT License"),
          "Expected MIT license metadata and notice")
    ext = manifest["extensions"]["com.openai"]
    version = manifest["version"]
    check(isinstance(version, str) and len(version) <= MAX_ZIP_NAME - len("inkspect-.zip"),
          "Expected a release version that fits the ZIP filename")
    parts = version.split(".")
    check(len(parts) == 3 and all(re.fullmatch(r"0|[1-9][0-9]*", part) for part in parts),
          "Expected a release version")
    check(manifest["mcpServers"] == "./.mcp.json" and manifest["skills"] == "./skills/", "Component paths")
    ui = manifest["interface"]
    for field, limit in (("displayName", 30), ("shortDescription", 30), ("longDescription", 4000)):
        value = ui.get(field)
        check(isinstance(value, str) and value.strip() and len(value) <= limit, field)
    for field in ("composerIcon", "logo"):
        check(ui[field] == "./assets/icon.png", field)
    cases = ext["review"]["test_cases"]
    check(len(cases["positive"]) == 5 and len(cases["negative"]) == 3, "Check review cases")
    servers = json.loads(contents[".mcp.json"])["mcpServers"]
    check(list(servers) == ["inkspect"], "Only the Inkspect server is supported")
    server = servers["inkspect"]
    check(set(server) == {"url", "extensions"}, "Unexpected transport")
    auth = server["extensions"]["com.openai"]["auth"]
    origin = "https://app.inkspect.si"
    check(server["url"] == auth["resource"] == origin + "/mcp", "Incorrect MCP audience")
    check(auth["type"] == "oauth" and auth["baseScopes"] == ["reviews.read"]
          and auth.get("defaultScopes") == [] and auth.get("oidcEnabled") is False, "Incorrect access")
    check(auth.get("authorizationServerBase") == origin, "Incorrect OAuth issuer")
    check(auth["authorizationUrl"] == origin + "/oauth/authorize" and auth["tokenUrl"] == origin + "/oauth/token", "Incorrect endpoints")
    check(auth["client"] == {"mode": "provided", "clientId": "inkspect-openai", "tokenEndpointAuthMethod": "none"}, "Incorrect client")
    return f"inkspect-{version}.zip"


def main():
    root = os.open(ROOT, DIRECTORY_FLAGS)
    try:
        check_trusted(root, "checkout")
        contents = {name: read_source(root, name) for name in FILES}
        filename = validate(contents)
        publish(root, filename, contents)
    finally:
        os.close(root)
    print(ROOT / "dist" / filename)


if __name__ == "__main__":
    main()
