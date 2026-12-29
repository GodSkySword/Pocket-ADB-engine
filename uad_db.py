#!/data/data/com.termux/files/usr/bin/env python3
import json, re, time
from collections import Counter
from pathlib import Path

DB_PATH = Path.home() / "pocket-ai" / "uad_lists.json"
_CACHE = {"mtime": None, "raw": {}, "lower": {}, "counts": {}}
_STOP = {
    "kya","hai","hain","kaise","kis","kaun","mera","mere","meri","iske","iska",
    "kar","karo","karna","sakte","sakta","nahi","haan","bhai","please","help",
    "this","that","with","from","what","which","does","will","have","about",
    "phone","mobile","device","android","apps","check","batao","bata","dekh",
    "delete","remove","uninstall","disable","safe","unsafe","bloat","bloatware",
    "list","free","clean","cleanup","hata","hatana","uda","udana","zaruri",
    "faltu","lag","hang","slow","speed","ram","battery","system","kaam",
}
_BLOAT_TRIGGERS = (
    "bloat","debloat","delete","remove","uninstall","disable","safe","clean",
    "cleanup","hata","hatana","uda","udana","zaruri","faltu","lag","hang",
    "slow","speed","ram","battery","optimize","list","kaam","kam","background",
)


def _load():
    if not DB_PATH.is_file():
        return {}, {}, {}
    try:
        mt = DB_PATH.stat().st_mtime
        if _CACHE["mtime"] == mt and _CACHE["raw"]:
            return _CACHE["raw"], _CACHE["lower"], _CACHE["counts"]
        data = json.loads(DB_PATH.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            return {}, {}, {}
        lower = {k.lower(): k for k in data.keys()}
        counts = dict(Counter((v.get("removal") or "Unknown") for v in data.values() if isinstance(v, dict)))
        _CACHE.update({"mtime": mt, "raw": data, "lower": lower, "counts": counts})
        return data, lower, counts
    except Exception:
        return {}, {}, {}


def _clean(text, limit=220):
    s = re.sub(r"\s+", " ", str(text or "")).strip()
    return (s[:limit - 1] + "…") if len(s) > limit else s


def status():
    raw, _, counts = _load()
    if not raw:
        return {"loaded": False, "count": 0, "counts": {}, "updated": ""}
    upd = time.strftime("%d %b %Y", time.localtime(_CACHE["mtime"])) if _CACHE["mtime"] else ""
    return {"loaded": True, "count": len(raw), "counts": counts, "updated": upd}


def lookup(pkg, desc_limit=240):
    raw, lower, _ = _load()
    if not raw or not pkg:
        return None
    key = pkg if pkg in raw else lower.get(pkg.lower())
    if not key:
        return None
    e = raw.get(key) or {}
    return {
        "pkg": key,
        "removal": e.get("removal") or "Unknown",
        "list": e.get("list") or "",
        "desc": _clean(e.get("description"), desc_limit),
        "dependencies": list((e.get("dependencies") or [])[:6]),
        "neededBy": list((e.get("neededBy") or [])[:6]),
    }


def is_unsafe(pkg):
    info = lookup(pkg, desc_limit=40)
    return bool(info and info["removal"] == "Unsafe")


def build_ai_brief(prompt, dev, adb_shell):
    raw, lower, counts = _load()
    if not raw:
        return {"loaded": False, "note": "uad_lists.json not found in ~/pocket-ai/"}

    p_low = (prompt or "").lower()
    pkg_hints = list(dict.fromkeys(
        re.findall(r"\b(?:com|org|net|vendor|android|miui|oplus|coloros|samsung|xiaomi|google)\.[a-z0-9._-]+", p_low)
    ))
    kw_tokens = [
        t for t in re.findall(r"[a-z0-9]{4,}", p_low)
        if t not in _STOP
    ][:6]

    installed = []
    if dev.get("status") == "connected":
        _, out, _ = adb_shell(dev["serial"], "pm list packages -e", timeout=8)
        installed = sorted({
            l.replace("package:", "").strip()
            for l in out.splitlines() if l.startswith("package:")
        })
    inst_set = set(installed)
    inst_lower = {p.lower(): p for p in installed}

    brief = {
        "loaded": True,
        "db_total": len(raw),
        "matched_entries": [],
    }

    dev_counts = {"Recommended": 0, "Advanced": 0, "Expert": 0, "Unsafe": 0, "Unknown": 0}
    rec_samples = []
    care_samples = []
    if installed:
        for p in installed:
            info = lookup(p, desc_limit=70)
            rk = info["removal"] if info else "Unknown"
            dev_counts[rk] = dev_counts.get(rk, 0) + 1
            if info and rk == "Recommended" and info["list"].lower() != "aosp" and len(rec_samples) < 12:
                rec_samples.append({"pkg": p, "list": info["list"], "hint": _clean(info["desc"], 55)})
            if info and rk in ("Unsafe", "Expert") and info["list"].lower() in ("oem", "misc", "google") and len(care_samples) < 10:
                care_samples.append({"pkg": p, "risk": rk, "hint": _clean(info["desc"], 45)})
        brief["target_counts"] = dev_counts

    matched = []
    seen = set()

    def add_match(pkg_name):
        if len(matched) >= 10:
            return
        info = lookup(pkg_name, desc_limit=180)
        if not info or info["pkg"] in seen:
            return
        seen.add(info["pkg"])
        matched.append({
            "pkg": info["pkg"],
            "installed": info["pkg"] in inst_set or info["pkg"].lower() in inst_lower,
            "removal": info["removal"],
            "list": info["list"],
            "desc": info["desc"],
            "neededBy": info["neededBy"][:4],
        })

    for ph in pkg_hints:
        add_match(ph)

    if kw_tokens and len(matched) < 10:
        for p in installed:
            pl = p.lower()
            if any(k in pl for k in kw_tokens):
                add_match(p)
                if len(matched) >= 10:
                    break

    if kw_tokens and len(matched) < 10:
        for k in kw_tokens:
            for pk, entry in raw.items():
                if len(matched) >= 10:
                    break
                if pk in seen:
                    continue
                if k in pk.lower() or k in (entry.get("description") or "").lower():
                    add_match(pk)
            if len(matched) >= 10:
                break

    brief["matched_entries"] = matched
    if any(t in p_low for t in _BLOAT_TRIGGERS) and installed:
        brief["sample_recommended"] = rec_samples
        brief["sample_keep_or_care"] = care_samples
    return brief
