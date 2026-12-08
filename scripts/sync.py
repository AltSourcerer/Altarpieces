#!/usr/bin/env python3
"""Keep every source in this repo current, verifying each IPA before publishing it.

    python3 scripts/sync.py              # all apps
    python3 scripts/sync.py neofreebird  # just one

Each app is synced independently: one failing (a dead upstream, a bad IPA)
does not stop the others from updating. The exit code is non-zero if any
failed, so the workflow still goes red.

Apps:
  youmod       Mirrors upstream's AltStore source. Upstream rotates release
               tags and deletes old assets, so a pinned URL dies ~weekly.
  neofreebird  Follows NeoFreeBird/app GitHub releases (Twitter-branded
               sideload IPA, highest tweak version across the v6/v7 lines).
  serenity     Built here, so there is no upstream IPA to mirror. We check
               our own download still resolves and flag when TikTok on the
               App Store has moved past the version Serenity is built from.

Optional environment (set by the workflow):
  GITHUB_TOKEN        lifts the GitHub API rate limit
  COMMIT_MSG_FILE     one "Update <App> to <version>" line per updated source
  REBUILD_NOTICE_FILE after a successful check: title, blank line, body
                      when a self-built app is behind its App Store original;
                      empty when it is current; absent if the check failed
"""

import json
import os
import pathlib
import re
import sys
import tempfile
import urllib.request

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import ipa  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent


class SyncError(Exception):
    pass


# --- helpers ---------------------------------------------------------------

def request(url, method="GET"):
    headers = {"User-Agent": "altarpieces-sync"}
    token = os.environ.get("GITHUB_TOKEN")
    if token and url.startswith("https://api.github.com/"):
        headers["Authorization"] = f"Bearer {token}"
    return urllib.request.Request(url, method=method, headers=headers)


def fetch_json(url):
    with urllib.request.urlopen(request(url), timeout=120) as r:
        return json.load(r)


def url_ok(url):
    try:
        with urllib.request.urlopen(request(url, "HEAD"), timeout=60) as r:
            return r.status == 200
    except Exception:
        return False


def download_and_inspect(url):
    with tempfile.TemporaryDirectory() as tmp:
        path = pathlib.Path(tmp) / "app.ipa"
        with urllib.request.urlopen(request(url), timeout=600) as r, open(path, "wb") as f:
            while chunk := r.read(1 << 20):
                f.write(chunk)
        try:
            return ipa.inspect(path)
        except ipa.IPAError as e:
            raise SyncError(str(e))


def normalize(text):
    return text.replace("\r\n", "\n").replace("\r", "\n").strip()


def vtuple(v):
    return tuple(int(x) for x in re.findall(r"\d+", v))


def load(name):
    path = ROOT / name
    return path, json.loads(path.read_text())


def save(path, data):
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n")


def pinned_still_live(app, new_url):
    """True if we already point at new_url and it resolves; raise if it is dead."""
    if new_url != app.get("downloadURL"):
        return False
    if url_ok(new_url):
        return True
    raise SyncError(
        f"current downloadURL is dead and upstream has no replacement yet:\n  {new_url}"
    )


# --- apps ------------------------------------------------------------------

def sync_youmod():
    """Fields deliberately NOT copied from upstream:
    appPermissions (upstream ships shapes AltStore cannot decode), sourceURL
    (must point here), minOSVersion (upstream understates it; read the binary).
    """
    path, local = load("youmod.json")
    app = local["apps"][0]
    up = fetch_json(
        "https://raw.githubusercontent.com/mrdrvt99/Altstore-Repository/main/youmod.json"
    )["apps"][0]

    if pinned_still_live(app, up["downloadURL"]):
        return None

    print(f"  upstream moved: {app['version']} -> {up['version']}\n  {up['downloadURL']}")
    info = download_and_inspect(up["downloadURL"])

    if info["bundle_id"] != app["bundleIdentifier"]:
        raise SyncError(f"bundle id changed: {app['bundleIdentifier']} -> {info['bundle_id']}")
    if info["version"] != up["version"]:
        raise SyncError(f"IPA says {info['version']}, upstream metadata says {up['version']}")
    if info["size"] != up["size"]:
        raise SyncError(f"downloaded {info['size']} bytes, upstream declares {up['size']}")

    desc = normalize(up["versionDescription"])
    app.update(
        version=info["version"],
        versionDate=up["versionDate"],
        versionDescription=desc,
        downloadURL=up["downloadURL"],
        size=info["size"],
        sha256=info["sha256"],
    )
    app["versions"] = [{
        "version": info["version"],
        "date": up["versionDate"],
        "localizedDescription": desc,
        "downloadURL": up["downloadURL"],
        "size": info["size"],
        "sha256": info["sha256"],
        "minOSVersion": info["min_os"],
    }]
    save(path, local)
    return f"Update YouMod to {info['version']}"


NFB_ASSET = re.compile(r"^NeoFreeBird-sideloaded-Twitter_(\d+(?:\.\d+)*)_[\d.]+\.ipa$")


def clean_release_notes(body):
    """GitHub-flavoured release notes -> plain text AltStore can show."""
    lines = []
    for line in normalize(body or "").split("\n"):
        line = re.sub(r"^#+\s*", "", line)
        line = re.sub(r" by @\S+ in https://github\.com/\S+", "", line)
        line = re.sub(r"\[([^\]]+)\]\([^)]+\)", r"\1", line).rstrip()
        # Translator credits and contributor lists are long and say nothing
        # about the build; everything user-facing comes before them.
        if line in ("Localizations", "New Contributors") or line.startswith("**Full Changelog**"):
            break
        if re.fullmatch(r"Version [\d.]+", line):
            continue
        lines.append(line)
    return re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()


def sync_neofreebird():
    """The published version is the IPA's own CFBundleShortVersionString (the
    X version, e.g. 12.46.1) because AltStore rejects any mismatch; the
    NeoFreeBird tweak version goes in the release notes and subtitle.
    appPermissions are read from the binaries: upstream's are plain strings,
    which AltStore cannot decode.
    """
    path, local = load("neofreebird.json")
    app = local["apps"][0]

    best = None
    for rel in fetch_json("https://api.github.com/repos/NeoFreeBird/app/releases?per_page=30"):
        if rel["draft"] or rel["prerelease"]:
            continue
        for asset in rel["assets"]:
            m = NFB_ASSET.match(asset["name"])
            if m and (best is None or vtuple(m[1]) > vtuple(best[2])):
                best = (rel, asset, m[1])
    if best is None:
        raise SyncError("no release carries a sideloaded Twitter IPA")
    rel, asset, tweak = best
    url = asset["browser_download_url"]

    if pinned_still_live(app, url):
        return None

    print(f"  upstream moved: {app.get('downloadURL') or '(none)'}\n  -> {url}")
    info = download_and_inspect(url)

    if info["bundle_id"] != app["bundleIdentifier"]:
        raise SyncError(f"bundle id changed: {app['bundleIdentifier']} -> {info['bundle_id']}")
    if info["size"] != asset["size"]:
        raise SyncError(f"downloaded {info['size']} bytes, GitHub declares {asset['size']}")
    digest = asset.get("digest") or ""
    if digest.startswith("sha256:") and digest[7:] != info["sha256"]:
        raise SyncError(f"sha256 {info['sha256']} does not match GitHub's {digest}")

    date = rel["published_at"]
    desc = f"NeoFreeBird {tweak} (Twitter {info['version']})\n\n{clean_release_notes(rel['body'])}"
    app.update(
        subtitle=f"NeoFreeBird {tweak}",
        version=info["version"],
        buildVersion=info["build"],
        versionDate=date,
        versionDescription=desc,
        downloadURL=url,
        size=info["size"],
        sha256=info["sha256"],
        appPermissions=info["permissions"],
    )
    app["versions"] = [{
        "version": info["version"],
        "buildVersion": info["build"],
        "date": date,
        "localizedDescription": desc,
        "downloadURL": url,
        "size": info["size"],
        "sha256": info["sha256"],
        "minOSVersion": info["min_os"],
    }]
    save(path, local)
    return f"Update NeoFreeBird to {tweak} (Twitter {info['version']})"


def check_serenity():
    _, local = load("serenity.json")
    app = local["apps"][0]
    if not url_ok(app["downloadURL"]):
        raise SyncError(f"downloadURL is dead:\n  {app['downloadURL']}")

    built = app["version"].split("-")[0]
    store = fetch_json(
        f"https://itunes.apple.com/lookup?bundleId={app['bundleIdentifier']}&country=us"
    )["results"][0]
    notice = os.environ.get("REBUILD_NOTICE_FILE")
    if vtuple(store["version"]) <= vtuple(built):
        print(f"  built from TikTok {built}; App Store has {store['version']}")
        if notice:
            pathlib.Path(notice).write_text("")  # empty = checked and current
        return None

    print(f"  behind: built from TikTok {built}, App Store has {store['version']}")
    if notice:
        pathlib.Path(notice).write_text(
            f"Serenity rebuild: TikTok {store['version']} is out\n\n"
            f"Serenity {app['version']} is built from TikTok {built}. "
            f"The App Store has had {store['version']} since "
            f"{store['currentVersionReleaseDate'][:10]}.\n\n"
            f"This issue is kept up to date by the sync workflow and closes "
            f"itself once serenity.json is on {store['version']} or later.\n"
        )
    return None


APPS = {
    "youmod": sync_youmod,
    "neofreebird": sync_neofreebird,
    "serenity": check_serenity,
}

# One source with every app, for clients that take a single URL. Built from
# the per-app files, never edited by hand, so the two can never disagree.
COMBINED = "altarpieces.json"
COMBINED_FROM = ["neofreebird.json", "serenity.json", "youmod.json"]


def build_combined():
    path = ROOT / COMBINED
    combined = {
        "name": "Altarpieces",
        "identifier": "com.altarpieces",
        "apiVersion": "v2",
        "subtitle": "NeoFreeBird, Serenity and YouMod in one source",
        "description": "Every app from Altarpieces in one AltStore/Feather/SideStore/LiveContainer source. Kept current automatically.",
        "website": "https://github.com/AltSourcerer/Altarpieces",
        "sourceURL": f"https://raw.githubusercontent.com/AltSourcerer/Altarpieces/main/{COMBINED}",
        "apps": [app for name in COMBINED_FROM for app in load(name)[1]["apps"]],
        "news": [],
    }
    ids = [a["bundleIdentifier"] for a in combined["apps"]]
    if len(ids) != len(set(ids)):
        raise SyncError(f"duplicate bundle ids in {COMBINED}: {ids}")
    before = path.read_text() if path.exists() else None
    save(path, combined)
    return before != path.read_text()


def main(argv):
    names = argv or list(APPS)
    unknown = set(names) - set(APPS)
    if unknown:
        sys.exit(f"unknown app(s): {', '.join(sorted(unknown))}; known: {', '.join(APPS)}")

    updates, failures = [], []
    for name in names:
        print(f"{name}:")
        try:
            msg = APPS[name]()
        except Exception as e:  # keep going: one broken upstream must not block the rest
            failures.append(name)
            print(f"  error: {e}", file=sys.stderr)
            continue
        if msg:
            updates.append(msg)
            print(f"  {msg}")
        else:
            print("  no change")

    if build_combined() and not updates:
        updates.append(f"Rebuild {COMBINED}")

    if (msg_file := os.environ.get("COMMIT_MSG_FILE")) and updates:
        pathlib.Path(msg_file).write_text("\n".join(updates) + "\n")
    if failures:
        sys.exit(f"failed: {', '.join(failures)}")


if __name__ == "__main__":
    main(sys.argv[1:])
