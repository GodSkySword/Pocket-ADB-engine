#!/data/data/com.termux/files/usr/bin/bash
trap 'rm -f "$TMPDIR/MiCTS_2.6.apk" "$TMPDIR/VISTrigger_2.6.apk"' EXIT

find_apk() {
  local name="$1"
  if [ -f "$HOME/storage/downloads/$name" ]; then
    echo "$HOME/storage/downloads/$name"
  elif [ -f "/sdcard/Download/$name" ]; then
    echo "/sdcard/Download/$name"
  elif [ -x /debug_ramdisk/su ] && /debug_ramdisk/su -c "test -f '/sdcard/Download/$name'"; then
    /debug_ramdisk/su -c "cp -f '/sdcard/Download/$name' '$TMPDIR/$name' && chown $(id -u):$(id -g) '$TMPDIR/$name' && chmod 644 '$TMPDIR/$name'"
    echo "$TMPDIR/$name"
  fi
}

MICTS=$(find_apk "MiCTS_2.6.apk")
VIS=$(find_apk "VISTrigger_2.6.apk")

echo "=== Downloads Check ==="
[ -n "$MICTS" ] && echo "[OK] MiCTS_2.6.apk -> $MICTS" || echo "[--] MiCTS_2.6.apk nahi mili"
[ -n "$VIS" ] && echo "[OK] VISTrigger_2.6.apk -> $VIS" || echo "[--] VISTrigger_2.6.apk nahi mili"

if [ -z "$MICTS" ] && [ -z "$VIS" ]; then
  echo "[X] Files nahi milin. 'termux-setup-storage' run karke Allow karein."
  read -p "Enter dabayein..."
  exit 1
fi

adb start-server >/dev/null 2>&1
DEV=$(adb devices 2>/dev/null | awk 'NR>1 && $2=="device"{print $1; exit}')
if [ -z "$DEV" ] && [ -x /debug_ramdisk/su ]; then
  echo "[*] Root se ADB server start ho raha hai..."
  adb kill-server >/dev/null 2>&1
  SU_ERR=$(/debug_ramdisk/su -c "HOME='$HOME' TMPDIR='$TMPDIR' PATH='$PATH' LD_LIBRARY_PATH='$PREFIX/lib' adb start-server" 2>&1)
  sleep 1
  DEV=$(adb devices 2>/dev/null | awk 'NR>1 && $2=="device"{print $1; exit}')
fi
if [ -z "$DEV" ]; then
  UNAUTH=$(adb devices 2>/dev/null | awk 'NR>1 && $2=="unauthorized"{print $1; exit}')
  if [ -n "$UNAUTH" ]; then
    echo "[!] Dusre phone par 'Allow USB debugging' popup Allow karein."
    read -p "Allow karne ke baad Enter dabayein..."
    DEV=$(adb devices 2>/dev/null | awk 'NR>1 && $2=="device"{print $1; exit}')
  fi
fi
if [ -z "$DEV" ]; then
  echo "[X] Koi OTG phone connected nahi mila."
  [ -n "$SU_ERR" ] && echo "Root ADB note: $SU_ERR"
  read -p "Enter dabayein..."
  exit 1
fi

MODEL=$(adb -s "$DEV" shell getprop ro.product.model | tr -d '\r')
AVER=$(adb -s "$DEV" shell getprop ro.build.version.release | tr -d '\r')
echo ""
echo "CONNECTED: $MODEL (Android $AVER)"
echo "1) Sirf MiCTS_2.6.apk (Circle to Search)"
echo "2) Sirf VISTrigger_2.6.apk (Gemini Ask about screen)"
echo "3) Dono install karein"
read -p "Option chunein (1-3): " opt

INSTALLED=0
install_apk() {
  local label="$1" path="$2"
  if [ -z "$path" ]; then
    echo "[!] $label Downloads mein nahi mili."
    return 1
  fi
  echo "[*] Installing $label on $MODEL..."
  if adb -s "$DEV" install -r "$path"; then
    INSTALLED=1
  else
    echo "[X] $label install fail hua."
    return 1
  fi
}

case "$opt" in
  1) install_apk "MiCTS_2.6.apk" "$MICTS" ;;
  2) install_apk "VISTrigger_2.6.apk" "$VIS" ;;
  3) install_apk "MiCTS_2.6.apk" "$MICTS"; install_apk "VISTrigger_2.6.apk" "$VIS" ;;
  *) echo "[!] Galat option — koi setting change nahi hui." ;;
esac

if [ "$INSTALLED" -eq 1 ]; then
  echo "[*] Google assistant & battery whitelist set ho rahi hai..."
  GSVC="com.google.android.googlequicksearchbox/com.google.android.voiceinteraction.GsaVoiceInteractionService"
  adb -s "$DEV" shell settings --user 0 put secure assistant "$GSVC"
  adb -s "$DEV" shell settings --user 0 put secure voice_interaction_service "$GSVC"
  adb -s "$DEV" shell dumpsys deviceidle whitelist +com.google.android.googlequicksearchbox >/dev/null 2>&1
  echo "[DONE] Target phone par Google app updated rakhein aur MiCTS / VISTrigger open karke test karein."
fi
read -p "Band karne ke liye Enter dabayein..."
