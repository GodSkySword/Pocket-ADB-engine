#!/data/data/com.termux/files/usr/bin/env python3
import http.server, json, os, re, shlex, subprocess, threading, time
import urllib.error, urllib.parse, urllib.request
from pathlib import Path

PORT = 8765
IDLE_TIMEOUT = 900  # 15 minutes
BASE = Path.home() / "pocket-ai"
UI_FILE = BASE / "ui.html"
HIST_FILE = BASE / "ui_history.json"
AI_CFG = BASE / "ai_config.json"
import sys as _sys
_sys.path.insert(0, str(BASE))
import ai_engine
import uad_db
PREFIX = os.environ.get("PREFIX", "/data/data/com.termux/files/usr")
SU_BIN = "/debug_ramdisk/su"

CRITICAL_PKGS = {
    "android", "com.android.systemui", "com.android.settings",
    "com.android.phone", "com.android.providers.settings",
    "com.android.providers.contacts", "com.android.providers.telephony",
    "com.android.providers.media", "com.android.providers.media.module",
    "com.android.providers.downloads", "com.android.externalstorage",
    "com.android.packageinstaller", "com.google.android.packageinstaller",
    "com.android.permissioncontroller", "com.google.android.permissioncontroller",
    "com.android.documentsui", "com.google.android.documentsui",
    "com.android.networkstack", "com.google.android.networkstack",
    "com.android.captiveportallogin", "com.android.server.telecom",
    "com.android.keychain", "com.android.certinstaller", "com.android.shell",
    "com.android.webview", "com.google.android.webview",
    "com.android.nfc", "com.android.bluetooth",
    "com.android.launcher3", "com.google.android.apps.nexuslauncher",
    "com.android.inputmethod.latin", "com.google.android.inputmethod.latin",
    "com.google.android.gms", "com.android.vending",
}
RUNTIME_PERMS = [
    "CAMERA", "RECORD_AUDIO", "ACCESS_FINE_LOCATION",
    "ACCESS_COARSE_LOCATION", "READ_SMS", "RECEIVE_SMS",
    "READ_CONTACTS", "READ_CALL_LOG",
]
APPOP_PERMS = {"SYSTEM_ALERT_WINDOW", "REQUEST_INSTALL_PACKAGES"}
PKG_RE = re.compile(r"^[a-zA-Z0-9._]+$")
PROP_RE = re.compile(r"^\[(.+?)\]: \[(.*)\]$")

LAST_ACTIVITY = time.monotonic()
SHUTTING_DOWN = False
ADB_LOCK = threading.Lock()
_LAST_CTX_SERIAL = ""
TMPDIR_ENV = os.environ.get("TMPDIR", f"{PREFIX}/tmp")


def release_wakelock():
    try:
        subprocess.run(["termux-wake-unlock"], stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=3)
    except Exception:
        pass


def stop_soon():
    global SHUTTING_DOWN
    if SHUTTING_DOWN:
        return
    SHUTTING_DOWN = True
    def _bye():
        time.sleep(0.35)
        release_wakelock()
        os._exit(0)
    threading.Thread(target=_bye, daemon=True).start()


def idle_watcher():
    while True:
        time.sleep(30)
        if time.monotonic() - LAST_ACTIVITY > IDLE_TIMEOUT:
            release_wakelock()
            os._exit(0)


def run_cmd(args, timeout=15):
    try:
        p = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return p.returncode, (p.stdout or "").replace("\r", ""), (p.stderr or "").replace("\r", "")
    except subprocess.TimeoutExpired:
        return 124, "", "Command timed out"
    except Exception as e:
        return 1, "", str(e)


def parse_adb_devices():
    _, out, _ = run_cmd(["adb", "devices"], timeout=6)
    dev, unauth = None, None
    for line in out.splitlines()[1:]:
        parts = line.strip().split()
        if len(parts) >= 2:
            if parts[1] == "device" and not dev:
                dev = parts[0]
            elif parts[1] == "unauthorized" and not unauth:
                unauth = parts[0]
    return dev, unauth


def get_device(force_root=False):
    with ADB_LOCK:
        run_cmd(["adb", "start-server"], timeout=6)
        dev, unauth = parse_adb_devices()
        if not dev and not unauth and force_root and os.path.exists(SU_BIN):
            run_cmd(["adb", "kill-server"], timeout=5)
            su_cmd = (
                f"HOME={shlex.quote(str(Path.home()))} "
                f"TMPDIR={shlex.quote(TMPDIR_ENV)} "
                f"PATH={shlex.quote(os.environ.get('PATH', ''))} "
                f"LD_LIBRARY_PATH={shlex.quote(PREFIX + '/lib')} adb start-server"
            )
            run_cmd([SU_BIN, "-c", su_cmd], timeout=10)
            time.sleep(0.8)
            dev, unauth = parse_adb_devices()
    if not dev:
        return {"status": "unauthorized" if unauth else "disconnected", "serial": unauth or ""}
    _, info_raw, _ = run_cmd([
        "adb", "-s", dev, "shell",
        "getprop ro.product.model; getprop ro.product.manufacturer; getprop ro.build.version.release; getprop ro.build.version.sdk"
    ], timeout=6)
    lines = [x.strip() for x in info_raw.splitlines()] + ["", "", "", ""]
    return {
        "status": "connected", "serial": dev,
        "model": lines[0] or "Android Device",
        "brand": lines[1] or "",
        "android": lines[2] or "?",
        "sdk": lines[3] or "?",
    }


def adb_shell(dev, cmd_str, timeout=20):
    return run_cmd(["adb", "-s", dev, "shell", cmd_str], timeout=timeout)


def pretty_name(pkg):
    parts = [p for p in pkg.split(".") if p not in {"com", "org", "net", "io", "in", "android", "app"}]
    if not parts:
        return pkg
    return " ".join(w.replace("_", " ").replace("-", " ").title() for w in parts[-2:])


def load_json(path, default):
    try:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        pass
    return default


def save_json(path, data, private=False):
    path.write_text(json.dumps(data, indent=2), encoding="utf-8")
    if private:
        try:
            os.chmod(path, 0o600)
        except Exception:
            pass


def get_ram_storage(dev):
    _, out, _ = adb_shell(dev, "cat /proc/meminfo | grep -E 'MemTotal|MemAvailable'; echo '---DF---'; df -k /data", timeout=10)
    mem_total = mem_avail = 0
    stg_total = stg_used = stg_free = 0
    in_df = False
    df_lines = []
    for line in out.splitlines():
        if line.strip() == "---DF---":
            in_df = True
            continue
        if not in_df:
            if line.startswith("MemTotal:"):
                mem_total = int(line.split()[1])
            elif line.startswith("MemAvailable:"):
                mem_avail = int(line.split()[1])
        else:
            df_lines.append(line.strip())
    if len(df_lines) >= 2:
        toks = " ".join(df_lines[1:]).split()
        if len(toks) >= 4 and toks[1].isdigit() and toks[2].isdigit() and toks[3].isdigit():
            stg_total, stg_used, stg_free = int(toks[1]), int(toks[2]), int(toks[3])
    return {
        "ram_total_mb": round(mem_total / 1024),
        "ram_free_mb": round(mem_avail / 1024),
        "ram_used_pct": round(((mem_total - mem_avail) / mem_total) * 100) if mem_total else 0,
        "stg_total_gb": round(stg_total / (1024 * 1024), 1),
        "stg_free_gb": round(stg_free / (1024 * 1024), 1),
        "stg_used_pct": round((stg_used / stg_total) * 100) if stg_total else 0,
    }


def list_apps(dev, scope):
    if scope == "history":
        return load_json(HIST_FILE, [])
    flags = {"user": "-3 -e", "system": "-s -e", "disabled": "-d"}.get(scope, "-3 -e")
    _, out, _ = adb_shell(dev, f"pm list packages {flags}", timeout=15)
    pkgs = sorted({l.replace("package:", "").strip() for l in out.splitlines() if l.startswith("package:")})
    items = []
    for p in pkgs:
        if not PKG_RE.match(p):
            continue
        meta = uad_db.lookup(p, desc_limit=240)
        removal = meta["removal"] if meta else "Unknown"
        items.append({
            "pkg": p,
            "name": pretty_name(p),
            "protected": (p in CRITICAL_PKGS) or (removal == "Unsafe"),
            "lock_reason": "core" if p in CRITICAL_PKGS else ("unsafe" if removal == "Unsafe" else ""),
            "removal": removal,
            "uad_list": meta["list"] if meta else "",
            "desc": meta["desc"] if meta else "",
            "needed_by": meta["neededBy"] if meta else [],
        })
    return items


def app_action(dev, pkg, action, model=""):
    if not PKG_RE.match(pkg):
        return {"ok": False, "pkg": pkg, "msg": "Invalid package name"}
    if action in ("uninstall", "disable"):
        if pkg in CRITICAL_PKGS:
            return {"ok": False, "pkg": pkg, "msg": "SKIPPED (Critical System App)"}
        if uad_db.is_unsafe(pkg):
            return {"ok": False, "pkg": pkg, "msg": "SKIPPED (UAD-ng Unsafe - bootloop risk)"}
    if action == "uninstall":
        _, out, err = adb_shell(dev, f"pm uninstall --user 0 {pkg}", timeout=20)
        ok = "Success" in out
    elif action == "disable":
        _, out, err = adb_shell(dev, f"pm disable-user --user 0 {pkg}", timeout=15)
        ok = "disabled" in out.lower() or "Success" in out
    elif action == "restore":
        _, out, err = adb_shell(dev, f"pm install-existing --user 0 {pkg}", timeout=20)
        if "unknown command" in (out + err).lower():
            _, out, err = adb_shell(dev, f"cmd package install-existing {pkg}", timeout=20)
        ok = "installed for user" in out.lower() or "success" in out.lower()
    elif action == "enable":
        _, out, err = adb_shell(dev, f"pm enable {pkg}", timeout=15)
        ok = "enabled" in out.lower() or "success" in out.lower()
    else:
        return {"ok": False, "pkg": pkg, "msg": "Unknown action"}

    msg = (out or err or "Done").strip().splitlines()[0][:120]
    if ok:
        hist = load_json(HIST_FILE, [])
        if action in ("uninstall", "disable"):
            hist = [h for h in hist if h.get("pkg") != pkg]
            hist.insert(0, {"pkg": pkg, "name": pretty_name(pkg), "action": action, "model": model, "ts": time.strftime("%d %b %H:%M")})
            save_json(HIST_FILE, hist[:200])
        elif action in ("restore", "enable"):
            hist = [h for h in hist if h.get("pkg") != pkg]
            save_json(HIST_FILE, hist)
    return {"ok": ok, "pkg": pkg, "msg": msg}


def doctor_report(dev):
    _, props_raw, _ = adb_shell(dev, "getprop", timeout=10)
    props = {}
    for line in props_raw.splitlines():
        m = PROP_RE.match(line.strip())
        if m:
            props[m.group(1)] = m.group(2)

    _, bat_raw, _ = adb_shell(dev, "dumpsys battery", timeout=10)
    bat = {}
    for line in bat_raw.splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            bat[k.strip().lower()] = v.strip()

    health_map = {"2": "Good", "3": "Overheat", "4": "Dead", "5": "Over Voltage", "6": "Failure", "7": "Cold"}
    status_map = {"2": "Charging", "3": "Discharging", "4": "Not Charging", "5": "Full"}
    temp_c = round(int(bat["temperature"]) / 10, 1) if bat.get("temperature", "").isdigit() else None
    volt_v = round(int(bat["voltage"]) / 1000, 2) if bat.get("voltage", "").isdigit() else None

    _, up_raw, _ = adb_shell(dev, "uptime -p 2>/dev/null || uptime", timeout=6)
    _, ps_raw, _ = adb_shell(dev, "ps -A -o RSS,NAME", timeout=10)
    apps = []
    for line in ps_raw.splitlines()[1:]:
        parts = line.strip().split(None, 1)
        if len(parts) == 2 and parts[0].isdigit():
            rss = int(parts[0])
            name = parts[1].strip()
            if rss > 15000 and ("." in name):
                apps.append((rss, name))
    apps.sort(reverse=True)
    top_apps = [{"name": pretty_name(n.split(":")[0]), "pkg": n, "mb": round(r / 1024, 1)} for r, n in apps[:10]]

    mfg = (
        props.get("ro.boot.manufacturedate")
        or props.get("ril.rfcal_date")
        or props.get("ro.vendor.build.date")
        or ""
    )
    lock_raw = props.get("ro.boot.flash.locked", "")
    bootloader = "Locked" if lock_raw == "1" else ("Unlocked" if lock_raw == "0" else "Unknown")
    rs = get_ram_storage(dev)

    return {
        "device": {
            "brand": props.get("ro.product.manufacturer", ""),
            "model": props.get("ro.product.model", ""),
            "codename": props.get("ro.product.device", ""),
            "chipset": props.get("ro.board.platform") or props.get("ro.hardware", ""),
            "android": props.get("ro.build.version.release", ""),
            "sdk": props.get("ro.build.version.sdk", ""),
            "build_id": props.get("ro.build.display.id", ""),
            "build_date": props.get("ro.build.date", ""),
            "oem_date": mfg,
            "security_patch": props.get("ro.build.version.security_patch", ""),
            "bootloader": bootloader,
            "verified_boot": props.get("ro.boot.verifiedbootstate", "unknown"),
            "uptime": up_raw.strip(),
        },
        "battery": {
            "level": int(bat["level"]) if bat.get("level", "").isdigit() else 0,
            "temp_c": temp_c,
            "voltage_v": volt_v,
            "health": health_map.get(bat.get("health", ""), "Unknown"),
            "status": status_map.get(bat.get("status", ""), "Unknown"),
            "tech": bat.get("technology", "Li-ion"),
            "cycles": bat.get("cycle count") or bat.get("cycle_count") or "N/A",
        },
        "memory": rs,
        "top_apps": top_apps,
    }


def privacy_scan(dev):
    _, third_raw, _ = adb_shell(dev, "pm list packages -3", timeout=15)
    third_pkgs = {l.replace("package:", "").strip() for l in third_raw.splitlines() if l.startswith("package:")}

    grep_pat = (
        "Package \\[|User [0-9]+:|installerPackageName=|installingPackageName=|"
        "android\\.permission\\.(CAMERA|RECORD_AUDIO|ACCESS_FINE_LOCATION|ACCESS_COARSE_LOCATION|"
        "READ_SMS|RECEIVE_SMS|READ_CONTACTS|READ_CALL_LOG): granted=true"
    )
    _, dump_raw, _ = adb_shell(dev, f"dumpsys package | grep -E '{grep_pat}'", timeout=60)
    _, overlay_raw, _ = adb_shell(dev, "appops query-op --user 0 SYSTEM_ALERT_WINDOW allow 2>/dev/null", timeout=10)
    _, inst_raw, _ = adb_shell(dev, "appops query-op --user 0 REQUEST_INSTALL_PACKAGES allow 2>/dev/null", timeout=10)
    overlay_set = {x.strip() for x in overlay_raw.splitlines() if PKG_RE.match(x.strip())}
    inst_set = {x.strip() for x in inst_raw.splitlines() if PKG_RE.match(x.strip())}

    info = {}
    cur = None
    in_user0 = True
    pkg_re = re.compile(r"Package \[([a-zA-Z0-9._]+)\]")
    user_re = re.compile(r"\bUser ([0-9]+):")
    inst_re = re.compile(r"(?:installerPackageName|installingPackageName)=([^\s]+)")
    perm_re = re.compile(r"android\.permission\.([A-Z_]+): granted=true")

    for line in dump_raw.splitlines():
        pm = pkg_re.search(line)
        if pm:
            cur = pm.group(1) if pm.group(1) in third_pkgs else None
            in_user0 = True
            if cur and cur not in info:
                info[cur] = {"installer": "unknown", "perms": set()}
            continue
        if not cur:
            continue
        um = user_re.search(line)
        if um:
            in_user0 = (um.group(1) == "0")
            continue
        im = inst_re.search(line)
        if im and info[cur]["installer"] == "unknown":
            val = im.group(1)
            info[cur]["installer"] = "sideloaded" if val in ("null", "") else val
        prm = perm_re.search(line)
        if prm and in_user0:
            info[cur]["perms"].add(prm.group(1))

    for p in third_pkgs:
        entry = info.setdefault(p, {"installer": "unknown", "perms": set()})
        if p in overlay_set:
            entry["perms"].add("SYSTEM_ALERT_WINDOW")
        if p in inst_set:
            entry["perms"].add("REQUEST_INSTALL_PACKAGES")

    results = []
    for p, d in info.items():
        perms = sorted(d["perms"])
        sideload = d["installer"] in ("sideloaded", "unknown") or "vending" not in d["installer"]
        score = len(perms) + (2 if sideload and perms else 0)
        if any(x in perms for x in ("READ_SMS", "RECEIVE_SMS", "READ_CALL_LOG", "RECORD_AUDIO", "CAMERA")) and sideload:
            score += 2
        if not perms and not sideload:
            continue
        risk = "HIGH" if score >= 4 else ("MED" if score >= 2 else "LOW")
        results.append({
            "pkg": p, "name": pretty_name(p),
            "installer": d["installer"], "sideloaded": sideload,
            "perms": perms, "risk": risk, "score": score,
        })
    results.sort(key=lambda x: (-x["score"], x["name"]))
    return results


def privacy_revoke(dev, pkg, perm):
    if not PKG_RE.match(pkg):
        return {"ok": False, "msg": "Invalid package"}
    if perm in APPOP_PERMS:
        rc, out, err = adb_shell(dev, f"appops set {pkg} {perm} ignore", timeout=10)
        return {"ok": rc == 0, "msg": (out or err or "Revoked").strip()}
    if perm in RUNTIME_PERMS:
        rc, out, err = adb_shell(dev, f"pm revoke {pkg} android.permission.{perm}", timeout=10)
        return {"ok": rc == 0, "msg": (out or err or "Revoked").strip()}
    return {"ok": False, "msg": "Unsupported permission"}


def apply_tweaks(dev, mode):
    before = get_ram_storage(dev)
    log = []
    if mode == "fast":
        cmds = [
            ("Animations 0.5x", "settings put global window_animation_scale 0.5 && settings put global transition_animation_scale 0.5 && settings put global animator_duration_scale 0.5"),
            ("Cached Apps Freezer ON", "settings put global cached_apps_freezer enabled"),
            ("Trim App Caches", "pm trim-caches 999G"),
            ("Clear Background Apps", "am kill-all"),
        ]
    elif mode == "ultra":
        cmds = [
            ("Animations OFF (0.0x)", "settings put global window_animation_scale 0.0 && settings put global transition_animation_scale 0.0 && settings put global animator_duration_scale 0.0"),
            ("Trim App Caches", "pm trim-caches 999G"),
            ("Clear Background Apps", "am kill-all"),
        ]
    elif mode == "art":
        cmds = [("Deep ART Optimize (bg-dexopt)", "cmd package bg-dexopt-job")]
    elif mode == "reset":
        cmds = [
            ("Reset Animations 1.0x", "settings put global window_animation_scale 1.0 && settings put global transition_animation_scale 1.0 && settings put global animator_duration_scale 1.0"),
            ("Reset Freezer Default", "settings put global cached_apps_freezer default"),
        ]
    else:
        return {"ok": False, "log": ["Invalid mode"], "before": before, "after": before}

    for label, cmd in cmds:
        rc, _, err = adb_shell(dev, cmd, timeout=600 if mode == "art" else 20)
        log.append(f"{'OK' if rc == 0 else 'WARN'} — {label}" + (f" ({err.strip()[:60]})" if rc != 0 and err else ""))
    after = get_ram_storage(dev)
    return {"ok": True, "log": log, "before": before, "after": after}


def check_safe_cmd(raw):
    s = (raw or "").strip()
    if not s:
        return False, [], "Empty command"
    s = re.sub(r"^adb\s+(?:-s\s+\S+\s+)?", "", s)
    if any(bad in s for bad in (";", "&&", "||", "|", "`", "$(", ">", "<", "\n", "\r")):
        return False, [], "Blocked shell chaining/redirect"
    if not s.startswith("shell "):
        return False, [], "Only 'adb shell ...' commands allowed"
    inner = s[6:].strip()
    try:
        toks = shlex.split(inner)
    except Exception:
        return False, [], "Unparseable command quotes"
    if not toks:
        return False, [], "Empty shell command"
    verb = toks[0]
    banned = {"rm", "dd", "mkfs", "format", "fastboot", "reboot", "wipe", "su", "magisk", "chmod", "chown", "mount"}
    if verb in banned or any(t in ("rm", "mkfs", "fastboot") for t in toks):
        return False, [], f"Blocked dangerous command: {verb}"
    allowed = {"pm", "cmd", "dumpsys", "getprop", "settings", "wm", "df", "uptime", "input", "cat", "am"}
    if verb not in allowed:
        return False, [], f"Command '{verb}' not in allowlist"
    if verb == "am" and (len(toks) < 2 or toks[1] not in ("kill-all", "get-current-user")):
        return False, [], "Only 'am kill-all' allowed"
    if verb == "cat" and (len(toks) < 2 or not toks[1].startswith("/proc/")):
        return False, [], "Only /proc/* reads allowed"
    if verb == "pm" and len(toks) >= 2:
        if toks[1] in ("clear", "reset-permissions"):
            return False, [], f"Blocked data-wiping command: pm {toks[1]}"
        if toks[1] in ("uninstall", "disable-user", "disable"):
            for cp in CRITICAL_PKGS:
                if cp in toks:
                    return False, [], f"Protected system package: {cp}"
            for t in toks[2:]:
                if "." in t and PKG_RE.match(t) and uad_db.is_unsafe(t):
                    return False, [], f"Blocked UAD-ng Unsafe package: {t}"
    if verb == "cmd" and len(toks) >= 3 and toks[1] == "package":
        if toks[2] in ("clear", "reset-permissions"):
            return False, [], f"Blocked data-wiping command: cmd package {toks[2]}"
        if toks[2] in ("uninstall", "disable-user", "disable"):
            for cp in CRITICAL_PKGS:
                if cp in toks:
                    return False, [], f"Protected system package: {cp}"
            for t in toks[3:]:
                if "." in t and PKG_RE.match(t) and uad_db.is_unsafe(t):
                    return False, [], f"Blocked UAD-ng Unsafe package: {t}"
    if verb == "settings" and len(toks) >= 2 and toks[1] == "delete":
        return False, [], "Blocked 'settings delete' (use put/get)"
    return True, toks, "Safe"


def call_groq(prompt, dev_info):
    cfg = load_json(AI_CFG, {})
    key = (cfg.get("api_key") or "").strip()
    model = (cfg.get("model") or "openai/gpt-oss-20b").strip()
    if not key:
        return {"ok": False, "error": "Pehle API Key save karein (Groq Console se free key mil jaati hai)."}

    sys_msg = (
        "You are Pocket Dev Agent running on a rooted Pixel 3 XL managing another Android device via OTG ADB.\n"
        f"Connected target: {dev_info.get('brand')} {dev_info.get('model')} (Android {dev_info.get('android')}, SDK {dev_info.get('sdk')}, status={dev_info.get('status')}).\n"
        "Respond ONLY in valid JSON with this exact shape:\n"
        '{"reply":"short helpful Hinglish reply","commands":[{"cmd":"adb shell ...","reason":"short Hinglish reason"}]}\n'
        "Rules: Suggest ONLY safe single 'adb shell' commands (pm, dumpsys, getprop, settings, wm, df, uptime, cat /proc/*, am kill-all, cmd). "
        "No pipes, no chaining (&& or ;), no rm/reboot/fastboot/su. If no command is needed, return commands: []."
    )
    payload = json.dumps({
        "model": model,
        "messages": [{"role": "system", "content": sys_msg}, {"role": "user", "content": prompt}],
        "temperature": 0.2,
    }).encode("utf-8")
    req = urllib.request.Request(
        "https://api.groq.com/openai/v1/chat/completions",
        data=payload,
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "User-Agent": "PocketDevAgent/1.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        content = data["choices"][0]["message"]["content"].strip()
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", errors="ignore")[:220]
        return {"ok": False, "error": f"API HTTP {e.code}: {body}"}
    except Exception as e:
        return {"ok": False, "error": f"Offline ya network error: {e}"}

    cleaned = re.sub(r"^```(?:json)?|```$", "", content, flags=re.MULTILINE).strip()
    parsed = None
    try:
        parsed = json.loads(cleaned)
    except Exception:
        m = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
        if m:
            try:
                parsed = json.loads(m.group(0))
            except Exception:
                pass
    if not isinstance(parsed, dict):
        return {"ok": True, "reply": content, "commands": []}

    cmds = []
    for item in (parsed.get("commands") or [])[:6]:
        raw_c = item.get("cmd", "") if isinstance(item, dict) else str(item)
        reason = item.get("reason", "") if isinstance(item, dict) else ""
        safe, _, why = check_safe_cmd(raw_c)
        cmds.append({"cmd": raw_c, "reason": reason, "safe": safe, "why": why})
    return {"ok": True, "reply": str(parsed.get("reply", "")), "commands": cmds}


class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        pass

    def touch(self):
        global LAST_ACTIVITY
        LAST_ACTIVITY = time.monotonic()

    def _is_local_req(self):
        host = (self.headers.get("Host") or "").split(":")[0].lower()
        if host not in ("127.0.0.1", "localhost", ""):
            return False
        origin = (self.headers.get("Origin") or "").strip().lower()
        if origin and origin not in (f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"):
            return False
        return True

    def send_json(self, obj, code=200):
        try:
            raw = json.dumps(obj).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def read_body(self):
        try:
            ln = int(self.headers.get("Content-Length", "0") or "0")
        except Exception:
            return {}
        if ln <= 0 or ln > 1000000:
            return {}
        try:
            return json.loads(self.rfile.read(ln).decode("utf-8"))
        except Exception:
            return {}

    def do_GET(self):
        global _LAST_CTX_SERIAL
        self.touch()
        if not self._is_local_req():
            return self.send_json({"error": "Forbidden"}, 403)
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/api/health":
            return self.send_json({"ok": True})
        if path == "/api/device":
            return self.send_json(get_device(force_root=True))
        if path == "/api/uad/status":
            return self.send_json(uad_db.status())
        if path == "/api/apps":
            scope = (qs.get("scope", ["user"])[0] or "user")
            dev = get_device(force_root=True)
            ust = uad_db.status()
            if scope == "history":
                return self.send_json({"ok": True, "device": dev, "apps": load_json(HIST_FILE, []), "uad": ust})
            if dev["status"] != "connected":
                return self.send_json({"ok": False, "device": dev, "apps": [], "uad": ust})
            return self.send_json({"ok": True, "device": dev, "apps": list_apps(dev["serial"], scope), "uad": ust})
        if path == "/api/doctor":
            dev = get_device(force_root=True)
            if dev["status"] != "connected":
                return self.send_json({"ok": False, "device": dev})
            return self.send_json({"ok": True, "device": dev, "report": doctor_report(dev["serial"])})
        if path == "/api/privacy":
            dev = get_device(force_root=True)
            if dev["status"] != "connected":
                return self.send_json({"ok": False, "device": dev, "items": []})
            return self.send_json({"ok": True, "device": dev, "items": privacy_scan(dev["serial"])})
        if path == "/api/tweaks/status":
            dev = get_device(force_root=True)
            if dev["status"] != "connected":
                return self.send_json({"ok": False, "device": dev})
            return self.send_json({"ok": True, "device": dev, "memory": get_ram_storage(dev["serial"])})
        if path == "/api/ai/context":
            dev = get_device(force_root=True)
            _LAST_CTX_SERIAL = dev.get("serial", "")
            return self.send_json(ai_engine.probe_context(dev, adb_shell))
        if path == "/api/ai/config":
            return self.send_json(ai_engine.public_cfg(load_json(AI_CFG, {})))

        if path in ("/", "/apps", "/doctor", "/privacy", "/tweaks", "/ai"):
            html = UI_FILE.read_bytes() if UI_FILE.exists() else b"<h1>ui.html missing</h1>"
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(html)))
            self.end_headers()
            try:
                self.wfile.write(html)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        self.send_json({"error": "Not found"}, 404)

    def do_POST(self):
        global _LAST_CTX_SERIAL
        self.touch()
        if not self._is_local_req():
            return self.send_json({"error": "Forbidden"}, 403)
        path = urllib.parse.urlparse(self.path).path
        data = self.read_body()

        if path == "/api/stop":
            self.send_json({"ok": True})
            stop_soon()
            return
        if path == "/api/app-action":
            dev = get_device(force_root=False)
            if dev["status"] != "connected":
                return self.send_json({"ok": False, "msg": "Device disconnected"})
            return self.send_json(app_action(dev["serial"], data.get("pkg", ""), data.get("action", ""), model=dev.get("model", "")))
        if path == "/api/privacy-revoke":
            dev = get_device(force_root=False)
            if dev["status"] != "connected":
                return self.send_json({"ok": False, "msg": "Device disconnected"})
            return self.send_json(privacy_revoke(dev["serial"], data.get("pkg", ""), data.get("perm", "")))
        if path == "/api/tweaks":
            dev = get_device(force_root=True)
            if dev["status"] != "connected":
                return self.send_json({"ok": False, "msg": "Device disconnected"})
            return self.send_json(apply_tweaks(dev["serial"], data.get("mode", "")))
        if path == "/api/ai/config":
            cfg = ai_engine.normalize_cfg(load_json(AI_CFG, {}))
            if data.get("provider") in ("gemini", "groq"):
                cfg["provider"] = data["provider"]
            if "auto_fallback" in data:
                cfg["auto_fallback"] = bool(data["auto_fallback"])
            if (data.get("gemini_key") or "").strip():
                cfg["gemini_key"] = data["gemini_key"].strip()
            if (data.get("gemini_model") or "").strip():
                cfg["gemini_model"] = data["gemini_model"].strip()
            if (data.get("groq_key") or "").strip():
                cfg["groq_key"] = data["groq_key"].strip()
            if (data.get("groq_model") or "").strip():
                cfg["groq_model"] = data["groq_model"].strip()
            save_json(AI_CFG, cfg, private=True)
            return self.send_json({"ok": True, **ai_engine.public_cfg(cfg)})
        if path == "/api/ai/chat":
            prompt = (data.get("prompt") or "").strip()
            if not prompt:
                return self.send_json({"ok": False, "error": "Khali prompt."})
            dev = get_device(force_root=True)
            cur_serial = dev.get("serial", "")
            ctx = data.get("ctx")
            refreshed = False
            if (
                not isinstance(ctx, dict)
                or "target" not in ctx
                or cur_serial != _LAST_CTX_SERIAL
                or ctx.get("target", {}).get("status") != dev.get("status")
            ):
                ctx = ai_engine.probe_context(dev, adb_shell)
                _LAST_CTX_SERIAL = cur_serial
                refreshed = True
            chat_ctx = dict(ctx)
            chat_ctx["uad_info"] = uad_db.build_ai_brief(prompt, dev, adb_shell)
            res = ai_engine.call_ai(prompt, chat_ctx, load_json(AI_CFG, {}), check_safe_cmd)
            res["ctx_ms"] = ctx.get("probe_ms", 0)
            res["ctx_refreshed"] = refreshed
            return self.send_json(res)
        if path == "/api/ai/local-action":
            dev = get_device(force_root=True)
            if dev["status"] != "connected":
                return self.send_json({"ok": False, "output": "Device disconnected."})
            return self.send_json(ai_engine.run_local_action(data.get("id", ""), dev["serial"], run_cmd, adb_shell))
        if path == "/api/ai/run":
            raw_c = data.get("cmd", "")
            ok, toks, why = check_safe_cmd(raw_c)
            if not ok:
                return self.send_json({"ok": False, "output": f"BLOCKED: {why}"})
            dev = get_device(force_root=True)
            if dev["status"] != "connected":
                return self.send_json({"ok": False, "output": "Device disconnected."})
            rc, out, err = run_cmd(["adb", "-s", dev["serial"], "shell"] + toks, timeout=25)
            txt = (out + ("\n" + err if err else "")).strip() or f"(Exit {rc}, no output)"
            return self.send_json({"ok": rc == 0, "output": txt[:2500]})

        self.send_json({"error": "Not found"}, 404)


if __name__ == "__main__":
    threading.Thread(target=idle_watcher, daemon=True).start()
    srv = http.server.ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    try:
        srv.serve_forever()
    finally:
        release_wakelock()
