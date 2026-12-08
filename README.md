# Altarpieces
Sources for AltStore, SideStore, Feather, LiveContainer and other signers.

**All apps in one source:** `https://raw.githubusercontent.com/AltSourcerer/Altarpieces/main/altarpieces.json`

Or add apps individually:

| App | Source URL |
|---|---|
| NeoFreeBird (Twitter) | `https://raw.githubusercontent.com/AltSourcerer/Altarpieces/main/neofreebird.json` |
| Serenity (TikTok) | `https://raw.githubusercontent.com/AltSourcerer/Altarpieces/main/serenity.json` |
| YouMod (YouTube) | `https://raw.githubusercontent.com/AltSourcerer/Altarpieces/main/youmod.json` |

`.github/workflows/sync.yml` runs `scripts/sync.py` every six hours. It re-points
NeoFreeBird and YouMod at their latest upstream IPA after checking it (version,
bundle id, size, sha256, entitlements), and opens an issue when TikTok on the
App Store is newer than the version Serenity is built from.
