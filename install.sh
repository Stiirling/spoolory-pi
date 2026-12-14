#!/usr/bin/env bash
# Spoolory Pi installieren: verbindet deinen Bambu-Lab-Drucker mit dem Filament Manager.
#   Einrichten:   den Befehl aus dem Filament Manager kopieren (Einstellungen -> Drucker verbinden)
#   Entfernen:    bash ~/spoolory/install.sh --entfernen
# Läuft auf Raspberry Pi OS (Lite reicht), z.B. auf einem Raspberry Pi Zero 2 W. Nochmal ausführen = aktualisieren.
set -euo pipefail
SRC="https://raw.githubusercontent.com/Stiirling/spoolory-pi/main"
SERVER="https://spoolory.app"

main() {
  local code="" dir="$HOME/spoolory" me
  me="$(id -un)"
  while [ $# -gt 0 ]; do
    case "$1" in
      --server) SERVER="${2:?Adresse fehlt}"; shift 2 ;;
      --entfernen)
        sudo systemctl disable --now spoolory-pi.service 2>/dev/null || true
        sudo rm -f /etc/systemd/system/spoolory-pi.service
        sudo systemctl daemon-reload
        rm -f "$dir/relay.py" "$dir/config.json" "$dir/install.sh"
        rmdir "$dir" 2>/dev/null || true
        echo "Entfernt. Lösch den Drucker zusätzlich im Filament Manager unter Einstellungen -> Drucker verbinden."
        return 0 ;;
      *) code="$1"; shift ;;
    esac
  done
  if [ "$me" = root ]; then
    echo "Bitte als normaler Benutzer starten, nicht mit sudo."; return 1
  fi
  echo "== Spoolory Pi: Drucker mit $SERVER verbinden"
  echo "== Benötigte Pakete (fragt evtl. nach deinem Pi-Passwort)"
  sudo apt-get update -qq
  sudo apt-get install -y -qq python3 python3-paho-mqtt curl >/dev/null

  mkdir -p "$dir"; chmod 700 "$dir"
  curl -fsSL "$SRC/relay.py" -o "$dir/relay.py.neu"
  python3 -m py_compile "$dir/relay.py.neu" || { echo "Das Skript wurde nicht vollständig geladen, bitte nochmal versuchen."; return 1; }
  rm -rf "$dir/__pycache__"
  mv "$dir/relay.py.neu" "$dir/relay.py"
  curl -fsSL "$SRC/install.sh" -o "$dir/install.sh" || true

  if [ -f "$dir/config.json" ] && [ -z "$code" ]; then
    echo "== Schon eingerichtet, nur aktualisiert"
  else
    # Die Eingaben kommen von der Tastatur, auch wenn dieses Skript über "curl | bash" läuft
    python3 "$dir/relay.py" --einrichten --server "$SERVER" ${code:+--code "$code"} </dev/tty
  fi

  sudo tee /etc/systemd/system/spoolory-pi.service >/dev/null <<EOF
[Unit]
Description=Spoolory Pi (Bambu-Drucker -> Filament Manager)
After=network-online.target
Wants=network-online.target

[Service]
User=$me
ExecStart=/usr/bin/python3 $dir/relay.py
WorkingDirectory=$dir
Restart=always
RestartSec=15
Environment=PYTHONUNBUFFERED=1
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ReadWritePaths=$dir
MemoryMax=200M

[Install]
WantedBy=multi-user.target
EOF
  sudo systemctl daemon-reload
  sudo systemctl enable -q spoolory-pi.service
  sudo systemctl restart spoolory-pi.service
  sleep 3
  if systemctl is-active -q spoolory-pi.service; then
    echo
    echo "Fertig! Der Raspberry Pi läuft ab jetzt von selbst, auch nach einem Stromausfall."
    echo "Deinen Drucker siehst du im Filament Manager unter „Drucker“."
    echo "Prüfen: python3 ~/spoolory/relay.py --test     Protokoll: journalctl -u spoolory-pi -n 50"
  else
    echo "Der Dienst startet nicht. Protokoll: journalctl -u spoolory-pi -n 50"; return 1
  fi
}
main "$@"          # erst ganz am Ende: so läuft nie ein halb geladenes Skript
