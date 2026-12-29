# Pocket ADB Engine

Offline-first Android OTG/ADB command, diagnostics and debloat engine built for Termux on a rooted Android controller device (Pixel 3 XL). Launches from **Termux:Widget** into a lightweight web UI on `http://127.0.0.1:8765` with zero Python `pip` dependencies.

## Features
- **Apps Manager (`/apps`):** Bulk checkboxes for `pm uninstall --user 0`, `disable-user`, and restore/undo history.
- **UAD-ng Safety Layer:** Offline integration with Universal Android Debloater Next Generation (`uad_lists.json`) for `Recommended`, `Advanced`, `Expert`, and `Unsafe` badges, dependency warnings, and locked critical packages.
- **Phone Doctor (`/doctor`):** Battery, thermals, RAM, storage, build/security patch date, bootloader status, and top RAM apps.
- **Privacy Scanner (`/privacy`):** Scans User 0 third-party/sideloaded apps for sensitive permissions with 1-tap revoke.
- **Universal Tweaks (`/tweaks`):** 0.5x/0.0x animations, cached apps freezer, cache trim, ART `bg-dexopt-job`, and stock reset.
- **Dual-AI Agent (`/ai`, online only):** Auto-context probe (target specs + local APK status) with Groq primary and Gemini fallback behind an ADB command allowlist.
- **Local CtS Helper:** `shortcuts/Install-CtS-Local.sh` installs locally downloaded `MiCTS_2.6.apk` / `VISTrigger_2.6.apk` and configures Google VIS assistant.

## Quick Setup
```bash
pkg install python android-tools curl termux-api
mkdir -p ~/pocket-ai ~/.shortcuts
cp server.py ai_engine.py uad_db.py ui.html launch_panel.sh ~/pocket-ai/
cp shortcuts/*.sh ~/.shortcuts/
chmod +x ~/pocket-ai/*.py ~/pocket-ai/launch_panel.sh ~/.shortcuts/*.sh

# Optional: download UAD-ng package database
curl -fL "https://raw.githubusercontent.com/Universal-Debloater-Alliance/universal-android-debloater-next-generation/main/resources/assets/uad_lists.json" \
  -o ~/pocket-ai/uad_lists.json

# Optional: AI setup (never commit ai_config.json)
cp ai_config.example.json ~/pocket-ai/ai_config.json
chmod 600 ~/pocket-ai/ai_config.json
```

## Notes
- Package classifications are fetched by the user from [UAD-ng](https://github.com/Universal-Debloater-Alliance/universal-android-debloater-next-generation) (GPL-3.0).
- No APKs or API keys are bundled in this repo. Prefer disabling apps before uninstalling.
