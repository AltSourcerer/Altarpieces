"""Read what an IPA actually contains, so source metadata never has to be trusted.

AltStore refuses to install when the source's version, bundle id or declared
permissions disagree with the IPA, so every field we publish comes from here.
"""

import hashlib
import plistlib
import re
import struct
import zipfile

# Entitlements every signer rewrites or AltStore manages itself; listing them
# in appPermissions is noise.
IGNORED_ENTITLEMENTS = {
    "application-identifier",
    "com.apple.developer.team-identifier",
    "get-task-allow",
}

PRIVACY_KEY = re.compile(r"^NS\w+UsageDescription$")


class IPAError(Exception):
    pass


def _entitlements_from_thin(data, base):
    magic = data[base:base + 4]
    if magic != b"\xcf\xfa\xed\xfe":
        raise IPAError("main executable is not a 64-bit little-endian Mach-O")
    ncmds, = struct.unpack_from("<I", data, base + 16)
    off = base + 32
    for _ in range(ncmds):
        cmd, size = struct.unpack_from("<II", data, off)
        if cmd == 0x1D:  # LC_CODE_SIGNATURE
            dataoff, _ = struct.unpack_from("<II", data, off + 8)
            sig = base + dataoff
            if struct.unpack_from(">I", data, sig)[0] != 0xFADE0CC0:
                raise IPAError("code signature is not a SuperBlob")
            count, = struct.unpack_from(">I", data, sig + 8)
            for i in range(count):
                _, boff = struct.unpack_from(">II", data, sig + 12 + i * 8)
                bmagic, blen = struct.unpack_from(">II", data, sig + boff)
                if bmagic == 0xFADE7171:  # CSMAGIC_EMBEDDED_ENTITLEMENTS
                    return plistlib.loads(data[sig + boff + 8:sig + boff + blen])
            return {}
        off += size
    return {}


def macho_entitlements(data):
    """Entitlements dict from a thin or fat Mach-O (arm64 slice preferred)."""
    magic, = struct.unpack_from(">I", data, 0)
    if magic not in (0xCAFEBABE, 0xCAFEBABF):
        return _entitlements_from_thin(data, 0)
    wide = magic == 0xCAFEBABF
    nfat, = struct.unpack_from(">I", data, 4)
    slices = []
    for i in range(nfat):
        if wide:
            cpu, _, offset, _, _, _ = struct.unpack_from(">iiQQII", data, 8 + i * 32)
        else:
            cpu, _, offset, _, _ = struct.unpack_from(">iiIII", data, 8 + i * 20)
        slices.append((cpu, offset))
    slices.sort(key=lambda s: s[0] != 0x0100000C)  # CPU_TYPE_ARM64 first
    return _entitlements_from_thin(data, slices[0][1])


def inspect(path):
    """Return the facts a source entry needs, read from the IPA at `path`."""
    sha = hashlib.sha256()
    size = 0
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            sha.update(chunk)
            size += len(chunk)

    try:
        z = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        raise IPAError("not a valid IPA (got HTML or a truncated file?)")

    with z:
        apps = [n for n in z.namelist() if re.fullmatch(r"Payload/[^/]+\.app/Info\.plist", n)]
        if len(apps) != 1:
            raise IPAError(f"expected one Payload/*.app, found {len(apps)}")
        app_dir = apps[0].rsplit("/", 1)[0]
        info = plistlib.loads(z.read(apps[0]))

        for name in (n for n in z.namelist() if n.endswith(".plist")):
            try:
                plistlib.loads(z.read(name))
            except Exception:
                raise IPAError(f"bundled plist does not parse: {name}")

        # AltStore checks the app and every extension, so publish the union.
        bundles = [(app_dir, info)] + [
            (n.rsplit("/", 1)[0], plistlib.loads(z.read(n)))
            for n in z.namelist()
            if re.fullmatch(re.escape(app_dir) + r"/(PlugIns|Extensions)/[^/]+\.appex/Info\.plist", n)
        ]
        ents = set()
        for bundle, plist in bundles:
            ents |= set(macho_entitlements(z.read(f"{bundle}/{plist['CFBundleExecutable']}")))

    privacy = sorted(
        (k, v) for k, v in info.items() if PRIVACY_KEY.match(k) and isinstance(v, str)
    )
    return {
        "sha256": sha.hexdigest(),
        "size": size,
        "bundle_id": info["CFBundleIdentifier"],
        "version": info["CFBundleShortVersionString"],
        "build": str(info.get("CFBundleVersion", "")),
        "min_os": info.get("MinimumOSVersion", ""),
        "permissions": {
            "entitlements": [
                {"name": e} for e in sorted(ents) if e not in IGNORED_ENTITLEMENTS
            ],
            "privacy": [{"name": k, "usageDescription": v} for k, v in privacy],
        },
    }
