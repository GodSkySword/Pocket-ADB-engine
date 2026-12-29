#!/data/data/com.termux/files/usr/bin/env python3
import json, os, re, subprocess, time
import urllib.error, urllib.request
from pathlib import Path

SU_BIN = "/debug_ramdisk/su"
TMPDIR = os.environ.get("TMPDIR", "/data/data/com.termux/files/usr/tmp")
APK_FILES = {
    "micts": "MiCTS_2.6.apk",
    "vistrigger": "VISTrigger_2.6.apk",
}
GSVC = "com.google.android.googlequicksearchbox/com.google.android.voiceinteraction.GsaVoiceInteractionService"
LOCAL_ACTIONS = {
    "install_micts": "Install MiCTS_2.6.apk (Downloads se)",
    "install_vistrigger": "Install VISTrigger_2.6.apk (Downloads se)",
    "set_google_vis": "Set Google as Default VIS Assistant + Whitelist",
    "test_micts_logcat": "Trigger MiCTS & Check Logcat (CtS Block Test)",
}
GEMINI_MODELS = ("gemini-3.5-flash-lite", "gemini-3.8-flash", "gemini-4-hydrogen")
GROQ_MODELS = ("openai/gpt-oss-20b", "openai/gpt-oss-120b", "qwen/qwen3.8-27b")

BATCH_CMD = (
    'echo "BRAND=$(getprop ro.product.manufacturer)"; '
    'echo "MODEL=$(getprop ro.product.model)"; '
    'echo "CODE=$(getprop ro.product.device)"; '
    'echo "AVER=$(getprop ro.build.version.release)"; '
    'echo "SDK=$(getprop ro.build.version.sdk)"; '
    'echo "ABI=$(getprop ro.product.cpu.abi)"; '
    'echo "BUILD=$(getprop ro.build.display.id)"; '
    'echo "PATCH=$(getprop ro.build.version.security_patch)"; '
    'echo "LOCK=$(getprop ro.boot.flash.locked)"; '
    'echo "MIUI=$(getprop ro.miui.ui.version.name)"; '
    'echo "OPLUS=$(getprop ro.build.version.oplusrom)"; '
    'echo "ONEUI=$(getprop ro.build.version.oneui)"; '
    'echo "ASST=$(settings --user 0 get secure assistant)"; '
    'echo "VIS=$(settings --user 0 get secure voice_interaction_service)"; '
    'echo "MEMKB=$(grep -m1 MemAvailable /proc/meminfo | tr -s " " | cut -d" " -f2)"; '
    'echo "STG=$(df -k /data | tail -n +2 | tr "\\n" " " | tr -s " ")"; '
    'echo "BAT=$(dumpsys battery | grep -E "^[ ]*(level|temperature):" | tr -d " " | tr "\\n" ",")"; '
    'echo "GVER=$(dumpsys package com.google.android.googlequicksearchbox 2>/dev/null | grep -m1 versionName= | cut -d= -f2)"; '
    'echo "TTS=$(pm path com.google.android.tts 2>/dev/null | head -n1)"; '
    'echo "MICTS=$(pm list packages 2>/dev/null | grep -i micts | head -n1 | cut -d: -f2)"; '
    'echo "VIST=$(pm list packages 2>/dev/null | grep -iE "vistrigger|vis_trigger" | head -n1 | cut -d: -f2)"; '
    'echo "PKG3=$(pm list packages -3 -e 2>/dev/null | wc -l)"'
)


def find_local_apk(filename):
    for p in (Path.home() / "storage" / "downloads" / filename, Path("/sdcard/Download") / filename):
        try:
            if p.is_file():
                return {"file": filename, "path": str(p), "mb": round(p.stat().st_size / (1024 * 1024), 2)}
        except Exception:
            pass
    if os.path.exists(SU_BIN):
        try:
            r = subprocess.run(
                [SU_BIN, "-c", f"test -f '/sdcard/Download/{filename}' && stat -c%s '/sdcard/Download/{filename}'"],
                capture_output=True, text=True, timeout=4,
            )
            if r.returncode == 0 and r.stdout.strip().isdigit():
                return {
                    "file": filename,
                    "path": f"/sdcard/Download/{filename}",
                    "mb": round(int(r.stdout.strip()) / (1024 * 1024), 2),
                    "root_copy": True,
                }
        except Exception:
            pass
    return None


def _prepare_apk(key):
    fname = APK_FILES.get(key)
    if not fname:
        return None, False
    info = find_local_apk(fname)
    if not info:
        return None, False
    if not info.get("root_copy"):
        return info["path"], False
    tmp_path = str(Path(TMPDIR) / fname)
    uid, gid = os.getuid(), os.getgid()
    r = subprocess.run(
        [SU_BIN, "-c", f"cp -f '{info['path']}' '{tmp_path}' && chown {uid}:{gid} '{tmp_path}' && chmod 644 '{tmp_path}'"],
        capture_output=True, text=True, timeout=10,
    )
    if r.returncode == 0 and os.path.isfile(tmp_path):
        return tmp_path, True
    return None, False


def probe_context(dev_info, adb_shell):
    t0 = time.time()
    local_apks = {}
    for k, fname in APK_FILES.items():
        local_apks[k] = find_local_apk(fname)

    ctx = {
        "host": {
            "device": "Pixel 3 XL (rooted Evolution X, Magisk, Termux)",
            "panel_url": "http://127.0.0.1:8765",
            "history_file": "~/pocket-ai/ui_history.json",
            "local_apks": {k: ({"file": v["file"], "mb": v["mb"]} if v else None) for k, v in local_apks.items()},
        },
        "target": {"status": dev_info.get("status", "disconnected")},
        "cts": {"ready": False, "note": "No OTG phone connected."},
        "probe_ms": 0,
    }

    if dev_info.get("status") != "connected":
        ctx["probe_ms"] = round((time.time() - t0) * 1000)
        return ctx

    _, raw, _ = adb_shell(dev_info["serial"], BATCH_CMD, timeout=10)
    kv = {}
    for line in raw.splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            kv[k.strip()] = v.strip()

    sdk_str = kv.get("SDK", "")
    sdk = int(sdk_str) if sdk_str.isdigit() else 0
    mem_mb = round(int(kv["MEMKB"]) / 1024) if kv.get("MEMKB", "").isdigit() else None
    stg_free_gb = stg_tot_gb = None
    stg_toks = kv.get("STG", "").split()
    if len(stg_toks) >= 4 and stg_toks[1].isdigit() and stg_toks[3].isdigit():
        stg_tot_gb = round(int(stg_toks[1]) / (1024 * 1024), 1)
        stg_free_gb = round(int(stg_toks[3]) / (1024 * 1024), 1)

    bat_level = bat_temp = None
    for part in kv.get("BAT", "").split(","):
        if part.startswith("level:") and part.split(":", 1)[1].isdigit():
            bat_level = int(part.split(":", 1)[1])
        elif part.startswith("temperature:") and part.split(":", 1)[1].isdigit():
            bat_temp = round(int(part.split(":", 1)[1]) / 10, 1)

    rom = "Stock/AOSP"
    if kv.get("MIUI"):
        rom = f"MIUI/HyperOS ({kv['MIUI']})"
    elif kv.get("OPLUS"):
        rom = f"ColorOS/RealmeUI ({kv['OPLUS']})"
    elif kv.get("ONEUI"):
        rom = f"OneUI ({kv['ONEUI']})"

    lock_v = kv.get("LOCK", "")
    bootloader = "Locked" if lock_v == "1" else ("Unlocked" if lock_v == "0" else "Unknown")
    google_ver = kv.get("GVER", "") or "NOT_INSTALLED"
    tts_ok = bool(kv.get("TTS"))
    asst = kv.get("ASST", "")
    vis = kv.get("VIS", "")
    vis_ok = ("googlequicksearchbox" in asst.lower()) and ("googlequicksearchbox" in vis.lower())
    micts_pkg = kv.get("MICTS", "")
    vist_pkg = kv.get("VIST", "")

    blockers = []
    if sdk and sdk < 28:
        blockers.append("Android 9 (SDK 28)+ chahiye")
    if google_ver == "NOT_INSTALLED":
        blockers.append("Google App installed nahi hai")
    if not vis_ok:
        blockers.append("Default VIS/Assistant Google par set nahi hai")
    if "ColorOS" in rom and not tts_ok:
        blockers.append("ColorOS/Realme par Google Speech (TTS) recommended hai")

    if sdk >= 28 and google_ver != "NOT_INSTALLED":
        cts_note = "Android/Google ke hisaab se VIS method compatible lagta hai"
        if blockers:
            cts_note += " (setup pending: " + ", ".join(blockers) + ")"
        cts_note += ". Final confirm ke liye install ke baad logcat check zaroori hai (Google server-side block possible)."
    else:
        cts_note = "Abhi compatible/ready nahi: " + (", ".join(blockers) or "SDK/Google check unavailable")

    ctx["target"] = {
        "status": "connected",
        "brand": kv.get("BRAND", dev_info.get("brand", "")),
        "model": kv.get("MODEL", dev_info.get("model", "")),
        "codename": kv.get("CODE", ""),
        "android": kv.get("AVER", dev_info.get("android", "")),
        "sdk": sdk or dev_info.get("sdk", ""),
        "abi": kv.get("ABI", ""),
        "rom": rom,
        "security_patch": kv.get("PATCH", ""),
        "bootloader": bootloader,
        "free_ram_mb": mem_mb,
        "storage_free_gb": stg_free_gb,
        "storage_total_gb": stg_tot_gb,
        "battery_pct": bat_level,
        "battery_temp_c": bat_temp,
        "enabled_3rd_party_apps": int(kv["PKG3"]) if kv.get("PKG3", "").isdigit() else None,
        "google_app_version": google_ver,
        "google_tts_installed": tts_ok,
        "assistant_is_google": vis_ok,
        "micts_installed": micts_pkg or "no",
        "vistrigger_installed": vist_pkg or "no",
    }
    ctx["cts"] = {
        "ready": sdk >= 28 and google_ver != "NOT_INSTALLED" and vis_ok,
        "sdk_ok": sdk >= 28,
        "google_ok": google_ver != "NOT_INSTALLED",
        "vis_ok": vis_ok,
        "tts_ok": tts_ok,
        "blockers": blockers,
        "note": cts_note,
    }
    ctx["probe_ms"] = round((time.time() - t0) * 1000)
    return ctx


def run_local_action(action_id, dev_serial, run_cmd, adb_shell):
    if action_id in ("install_micts", "install_vistrigger"):
        key = "micts" if action_id == "install_micts" else "vistrigger"
        path, is_tmp = _prepare_apk(key)
        if not path:
            return {"ok": False, "output": f"{APK_FILES[key]} Pixel 3 XL ke Downloads folder mein nahi mili."}
        try:
            rc, out, err = run_cmd(["adb", "-s", dev_serial, "install", "-r", path], timeout=45)
            txt = (out + ("\n" + err if err else "")).strip()
            return {"ok": rc == 0 and "Success" in out, "output": txt or f"Exit {rc}"}
        finally:
            if is_tmp:
                try:
                    os.remove(path)
                except Exception:
                    pass

    if action_id == "set_google_vis":
        c1 = f"settings --user 0 put secure assistant {GSVC}"
        c2 = f"settings --user 0 put secure voice_interaction_service {GSVC}"
        c3 = "dumpsys deviceidle whitelist +com.google.android.googlequicksearchbox"
        r1, o1, e1 = adb_shell(dev_serial, c1, timeout=10)
        r2, o2, e2 = adb_shell(dev_serial, c2, timeout=10)
        r3, o3, e3 = adb_shell(dev_serial, c3, timeout=10)
        ok = (r1 == 0 and r2 == 0)
        lines = [
            f"assistant: {'OK' if r1 == 0 else e1.strip() or o1.strip()}",
            f"voice_interaction_service: {'OK' if r2 == 0 else e2.strip() or o2.strip()}",
            f"battery whitelist: {'OK' if r3 == 0 else e3.strip() or o3.strip()}",
        ]
        return {"ok": ok, "output": "\n".join(lines)}

    if action_id == "test_micts_logcat":
        _, raw, _ = adb_shell(dev_serial, "pm list packages | grep -i micts | head -n1 | cut -d: -f2", timeout=8)
        pkg = raw.strip()
        if not pkg or not re.match(r"^[a-zA-Z0-9._]+$", pkg):
            return {"ok": False, "output": "Target phone par MiCTS installed nahi hai. Pehle Install MiCTS_2.6.apk chalayein."}
        adb_shell(dev_serial, "logcat -c", timeout=6)
        adb_shell(dev_serial, f"monkey -p {pkg} -c android.intent.category.LAUNCHER 1", timeout=8)
        time.sleep(3)
        _, log_out, _ = adb_shell(dev_serial, "logcat -d | grep -iE 'Omni invocation failed|VoiceInteraction|MiCTS' | tail -n 12", timeout=10)
        if "omni invocation failed" in log_out.lower():
            return {"ok": False, "output": "BLOCKED BY GOOGLE (server-side disable):\n" + log_out.strip()}
        msg = "Trigger sent! Target screen check karein ki Circle to Search khula ya nahi."
        if log_out.strip():
            msg += "\n\nLogs:\n" + log_out.strip()
        return {"ok": True, "output": msg}

    return {"ok": False, "output": "Unknown local action."}


def build_system_prompt(ctx):
    ctx_json = json.dumps(ctx, ensure_ascii=False)
    acts = ", ".join(f'"{k}" ({v})' for k, v in LOCAL_ACTIONS.items())
    return (
        "You are Pocket Dev AI Agent running inside Termux on a rooted Pixel 3 XL (Evolution X, Magisk). "
        "You manage a SEPARATE target Android phone connected via OTG ADB through a secured command allowlist. "
        "Never confuse the host (Pixel 3 XL) with the target device. Never fabricate package names, specs, or compatibility.\n\n"
        f"LIVE AUTO-PROBED CONTEXT (no serial/IMEI):\n{ctx_json}\n\n"
        f"ALLOWED LOCAL 1-TAP ACTIONS (use exact IDs in local_actions when relevant): {acts}\n\n"
        "CIRCLE TO SEARCH RULES:\n"
        "- MiCTS_2.6.apk triggers Circle to Search via VIS method on Android 9+ (SDK 28+); VISTrigger_2.6.apk triggers Gemini 'Ask about screen'.\n"
        "- Both need Google App installed and Google set as default assistant + voice_interaction_service.\n"
        "- On Realme/Oppo ColorOS, mention Google Speech (TTS) if missing and 'Disable permission monitoring' if install fails; on Xiaomi/Redmi mention 'Install via USB' & 'USB debugging (Security settings)'.\n"
        "- Always warn clearly that Google can still block Circle to Search server-side on some non-rooted models (verify with test_micts_logcat).\n\n"
        "OUTPUT STRICT JSON ONLY (no markdown fences) with keys:\n"
        '{"reply":"accurate concise Hinglish (Latin letters) answer grounded in the live context",'
        '"suggestions":["short proactive next step 1","short proactive next step 2"],'
        '"local_actions":["install_micts"],'
        '"commands":[{"cmd":"adb shell ...","reason":"short Hinglish reason"}]}\n'
        "COMMAND RULES: Suggest ONLY safe single 'adb shell' commands using: pm, cmd, dumpsys, getprop, settings, wm, df, uptime, cat /proc/*, am kill-all. "
        "NO pipes, NO chaining (&& ; ||), NO redirects, NO rm/dd/reboot/fastboot/su/magisk. Never suggest adb install (use local_actions instead).\n\n"
        "UAD-NG PACKAGE DATABASE RULES (from live context uad_info):\n"
        "- Never guess what a weirdly-named OEM/system package does from its name alone; trust uad_info.matched_entries first.\n"
        "- Removal tiers: Recommended (usually safe bloat/telemetry, still warn it is not 100% guaranteed on every ROM), "
        "Advanced (optional features may break), Expert (risky system/OEM service like thermal, security, installer), "
        "Unsafe (NEVER suggest removing — bootloop risk, blocked by allowlist).\n"
        "- If a package has neededBy entries, clearly warn what breaks. Prefer 'pm disable-user --user 0' before uninstall when unsure.\n"
        "- Mention that the user can also inspect every package's UAD-ng badge and description offline in the Apps tab."
    )


def _extract_json(text):
    cleaned = re.sub(r"^```(?:json)?|```$", "", text.strip(), flags=re.MULTILINE).strip()
    try:
        obj = json.loads(cleaned)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    m = re.search(r"\{.*\}", cleaned, flags=re.DOTALL)
    if m:
        try:
            obj = json.loads(m.group(0))
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    return None


def _call_gemini(api_key, model, sys_prompt, user_prompt):
    if not model or model not in GEMINI_MODELS:
        model = "gemini-3.5-flash-lite"
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    body = {
        "system_instruction": {"parts": [{"text": sys_prompt}]},
        "contents": [{"role": "user", "parts": [{"text": user_prompt}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "maxOutputTokens": 4096,
        },
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(body).encode("utf-8"),
        headers={"x-goog-api-key": api_key, "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=35) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    parts = data.get("candidates", [{}])[0].get("content", {}).get("parts", [])
    txt = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    return txt.strip(), model


def _call_groq(api_key, model, sys_prompt, user_prompt):
    if not model or model not in GROQ_MODELS:
        model = "openai/gpt-oss-20b"
    body = {
        "model": model,
        "messages": [
            {"role": "system", "content": sys_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": 0.2,
    }
    req = urllib.request.Request(
        "https://api.groq.com/openai/v1/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "PocketDevAgent/2.0",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        data = json.loads(resp.read().decode("utf-8"))
    return data["choices"][0]["message"]["content"].strip(), model


def normalize_cfg(cfg):
    cfg = dict(cfg or {})
    if cfg.get("api_key") and not cfg.get("groq_key"):
        if str(cfg["api_key"]).startswith("gsk_"):
            cfg["groq_key"] = cfg["api_key"]
    provider = cfg.get("provider") or ("gemini" if cfg.get("gemini_key") else "groq" if cfg.get("groq_key") else "gemini")
    return {
        "provider": provider if provider in ("gemini", "groq") else "gemini",
        "auto_fallback": bool(cfg.get("auto_fallback", True)),
        "gemini_key": (cfg.get("gemini_key") or "").strip(),
        "gemini_model": (cfg.get("gemini_model") or "gemini-3.5-flash-lite").strip(),
        "groq_key": (cfg.get("groq_key") or "").strip(),
        "groq_model": (cfg.get("groq_model") or "openai/gpt-oss-20b").strip(),
    }


def _hint(key):
    if not key:
        return ""
    return (key[:6] + "..." + key[-4:]) if len(key) > 12 else "Saved"


def public_cfg(cfg):
    c = normalize_cfg(cfg)
    return {
        "provider": c["provider"],
        "auto_fallback": c["auto_fallback"],
        "has_gemini": bool(c["gemini_key"]),
        "gemini_hint": _hint(c["gemini_key"]),
        "gemini_model": c["gemini_model"],
        "has_groq": bool(c["groq_key"]),
        "groq_hint": _hint(c["groq_key"]),
        "groq_model": c["groq_model"],
        "has_key": bool(c["gemini_key"] or c["groq_key"]),
    }


def call_ai(prompt, ctx, raw_cfg, check_safe_cmd):
    cfg = normalize_cfg(raw_cfg)
    order = [cfg["provider"]]
    other = "groq" if cfg["provider"] == "gemini" else "gemini"
    if cfg["auto_fallback"]:
        order.append(other)

    available = [p for p in order if cfg[f"{p}_key"]]
    if not available:
        return {"ok": False, "error": "Pehle AI Setup mein Gemini (AI Studio) ya Groq API key save karein."}

    sys_prompt = build_system_prompt(ctx)
    errors = []
    for idx, prov in enumerate(available):
        key = cfg[f"{prov}_key"]
        model = cfg[f"{prov}_model"]
        try:
            if prov == "gemini":
                txt, used_model = _call_gemini(key, model, sys_prompt, prompt)
            else:
                txt, used_model = _call_groq(key, model, sys_prompt, prompt)
            parsed = _extract_json(txt)
            if not parsed:
                return {
                    "ok": True,
                    "provider": prov,
                    "model": used_model,
                    "fallback_used": idx > 0,
                    "reply": txt,
                    "suggestions": [],
                    "local_actions": [],
                    "commands": [],
                }
            cmds = []
            for item in (parsed.get("commands") or [])[:6]:
                raw_c = item.get("cmd", "") if isinstance(item, dict) else str(item)
                reason = item.get("reason", "") if isinstance(item, dict) else ""
                safe, _, why = check_safe_cmd(raw_c)
                cmds.append({"cmd": raw_c, "reason": reason, "safe": safe, "why": why})
            lacts = []
            for aid in (parsed.get("local_actions") or []):
                if aid in LOCAL_ACTIONS and all(x["id"] != aid for x in lacts):
                    lacts.append({"id": aid, "label": LOCAL_ACTIONS[aid]})
            sugs = [str(s).strip() for s in (parsed.get("suggestions") or [])[:4] if str(s).strip()]
            return {
                "ok": True,
                "provider": prov,
                "model": used_model,
                "fallback_used": idx > 0,
                "reply": str(parsed.get("reply", "")),
                "suggestions": sugs,
                "local_actions": lacts,
                "commands": cmds,
            }
        except urllib.error.HTTPError as e:
            body = e.read().decode("utf-8", errors="ignore")[:180]
            errors.append(f"{prov} HTTP {e.code}: {body}")
        except Exception as e:
            errors.append(f"{prov} error: {e}")

    return {"ok": False, "error": " | ".join(errors)}
