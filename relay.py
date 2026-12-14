#!/usr/bin/env python3
"""Spoolory Pi: verbindet einen Bambu-Lab-Drucker im Heimnetz mit dem Filament Manager.

Was das Skript macht
  - liest den Status des Druckers über das Heimnetz mit (nur lesen, der Drucker wird nie gesteuert)
  - schickt Druckfortschritt und AMS-Belegung an den Filament Manager
  - lädt die Druckdatei des laufenden Drucks hoch, wenn der Filament Manager sie für den Verbrauch braucht

Was es nicht macht
  - Zugangscode, IP-Adresse und Seriennummer des Druckers verlassen diesen Raspberry Pi nie
  - es nimmt keine Befehle entgegen, öffnet keinen Zugang von außen und aktualisiert sich nicht heimlich selbst
  - Kamerabilder und andere Dateien werden nicht angefasst

Aufruf (macht install.sh alles von selbst):
  python3 relay.py --einrichten [--server URL] [--code CODE]     Drucker suchen, testen, verbinden
  python3 relay.py --test                                        Verbindung prüfen
  python3 relay.py                                               Dauerbetrieb (läuft als Dienst "spoolory-pi")
"""
import ftplib
import hashlib
import json
import os
import re
import select
import socket
import ssl
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

import paho.mqtt.client as mqtt

VERSION = "1.0"
HERE = Path(__file__).resolve().parent
CONF = HERE / "config.json"
MODELS = {"O1D": "H2D", "O1E": "H2D Pro", "O1S": "H2S", "O1C": "H2C", "BL-P001": "X1 Carbon", "BL-P002": "X1",
          "C13": "X1E", "C11": "P1P", "C12": "P1S", "N7": "P2S", "N1": "A1 mini", "N2S": "A1"}
KEEP = ("gcode_state", "layer_num", "total_layer_num", "subtask_name", "subtask_id", "task_id", "mc_percent", "mc_remaining_time",
        "mapping", "ams_mapping", "plate_idx", "gcode_start_time")
TRAY = ("tray_uuid", "tray_type", "tray_sub_brands", "tray_info_idx", "tray_color", "tray_weight", "nozzle_temp_min", "nozzle_temp_max", "remain", "remain_g")
ACTIVE = ("PREPARE", "RUNNING", "PAUSE")
MONTHS = {m: i for i, m in enumerate(("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"), 1)}
FILE_MAX = 95 * 1024 * 1024


def log(*a) -> None:
    print(*a, flush=True)


def no_check() -> ssl.SSLContext:
    """Drucker haben ein eigenes Zertifikat von Bambu. Gilt nur für die Verbindung zum Drucker im Heimnetz."""
    c = ssl.create_default_context()
    c.check_hostname = False
    c.verify_mode = ssl.CERT_NONE
    return c


# ---------------------------------------------------------------- Drucker suchen
def discover(seconds: float = 45, enough: float = 8) -> list:
    """Auf die regelmäßigen Meldungen der Drucker im Heimnetz lauschen. Nach dem ersten Fund noch kurz auf weitere warten."""
    socks, found, end = [], {}, time.monotonic() + seconds
    for port in (2021, 1990):
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("", port))
            s.setsockopt(socket.IPPROTO_IP, socket.IP_ADD_MEMBERSHIP, socket.inet_aton("239.255.255.250") + socket.inet_aton("0.0.0.0"))
        except OSError:
            pass
        socks.append(s)
    try:
        while time.monotonic() < end:
            for s in select.select(socks, [], [], 1)[0]:
                try:
                    data, addr = s.recvfrom(4096)
                except OSError:
                    continue
                h = {}
                for line in data.decode("utf-8", "replace").split("\r\n"):
                    k, _, v = line.partition(":")
                    h[k.strip().lower()] = v.strip()
                code, serial = h.get("devmodel.bambu.com"), h.get("usn")
                if code and serial and serial not in found:
                    found[serial] = {"serial": serial, "ip": addr[0], "model": MODELS.get(code, code), "name": h.get("devname.bambu.com", "")}
                    end = min(end, time.monotonic() + enough)
    finally:
        for s in socks:
            s.close()
    return list(found.values())


# ---------------------------------------------------------------- Druckerstatus (MQTT)
class Printer:
    def __init__(self, conf: dict):
        self.conf, self.lock = conf, threading.Lock()
        self.state, self.full, self.connected, self.error, self.refused = {}, False, False, "verbinde", False
        try:
            c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id="")
        except AttributeError:                          # paho-mqtt 1.x
            c = mqtt.Client(client_id="")
        self.client = c
        c.username_pw_set("bblp", conf["access_code"])
        c.tls_set_context(no_check())
        c.reconnect_delay_set(5, 60)
        c.on_connect, c.on_disconnect, c.on_message = self._on, self._off, self._msg
        c.connect_async(conf["ip"], 8883, keepalive=30)
        c.loop_start()

    def _on(self, client, userdata, flags, rc, *_):
        if getattr(rc, "is_failure", rc != 0):
            self.refused, self.error = True, "Zugangscode falsch"
            return
        self.connected, self.error, self.refused = True, "", False
        client.subscribe(f"device/{self.conf['serial']}/report")
        # Einmal den ganzen Status anfordern; danach meldet der Drucker Änderungen von selbst
        client.publish(f"device/{self.conf['serial']}/request", json.dumps({"pushing": {"sequence_id": "0", "command": "pushall"}}))

    def _off(self, *_):
        self.connected = False
        if not self.refused:
            self.error = "Drucker aus oder nicht erreichbar"

    def _msg(self, client, userdata, m):
        try:
            d = json.loads(m.payload).get("print")
        except (ValueError, AttributeError):
            return
        if isinstance(d, dict):
            with self.lock:
                merge(self.state, d)
                self.full = self.full or "gcode_state" in self.state

    def snapshot(self) -> dict:
        with self.lock:
            return json.loads(json.dumps(self.state))

    def stop(self):
        self.client.disconnect()
        self.client.loop_stop()


def merge(state: dict, d: dict) -> None:
    """Meldung in den Gesamtstand übernehmen. Manche Drucker (P1) schicken nur, was sich geändert hat."""
    for k in KEEP:
        if k in d:
            state[k] = d[k]
    if "ams_mapping" in d and "mapping" not in d:
        state.pop("mapping", None)                      # gilt für den neuen Druck
    a = d.get("ams")
    if isinstance(a, dict):
        st = state.setdefault("ams", {"ams": []})
        for k in ("tray_exist_bits", "tray_reading_bits", "tray_now"):
            if k in a:
                st[k] = a[k]
        for unit in a.get("ams") or []:
            u = next((x for x in st["ams"] if x["id"] == str(unit.get("id"))), None)
            if u is None:
                u = {"id": str(unit.get("id")), "tray": []}
                st["ams"].append(u)
            for t in unit.get("tray") or []:
                tid, new = str(t.get("id")), {k: t[k] for k in TRAY if k in t}
                old = next((x for x in u["tray"] if x["id"] == tid), None)
                if old is None:
                    u["tray"].append({"id": tid, **new})
                elif new:
                    old.update(new)
                elif set(t) <= {"id", "state"}:         # Fach ist leer
                    old.clear()
                    old["id"] = tid
    v = d.get("vt_tray")
    if isinstance(v, dict):
        state["vt_tray"] = {"id": "254", **{k: v[k] for k in TRAY if k in v}}


# ---------------------------------------------------------------- Speicherkarte / USB-Stick des Druckers (FTPS, nur lesen)
class FTPS(ftplib.FTP_TLS):
    """Bambu-Drucker sprechen von Anfang an TLS und wollen dieselbe Sitzung für die Datenverbindung."""

    def __init__(self, *a, **k):
        super().__init__(*a, **k)
        self._sock = None

    @property
    def sock(self):
        return self._sock

    @sock.setter
    def sock(self, v):
        self._sock = self.context.wrap_socket(v) if v is not None and not isinstance(v, ssl.SSLSocket) else v

    def ntransfercmd(self, cmd, rest=None):
        conn, size = ftplib.FTP.ntransfercmd(self, cmd, rest)
        return self.context.wrap_socket(conn, server_hostname=self.host, session=self.sock.session), size

    def read(self, cmd: str, sink, limit: int = 0) -> None:
        """Daten holen. Manche Drucker beenden die Verbindung unsauber: Das ist kein Fehler, wenn alles da ist."""
        self.voidcmd("TYPE I")
        conn, n = self.transfercmd(cmd), 0
        try:
            while True:
                try:
                    part = conn.recv(65536)
                except (ssl.SSLEOFError, ConnectionResetError):
                    break
                if not part:
                    break
                n += len(part)
                if limit and n > limit:
                    raise ValueError("Datei zu groß")
                sink(part)
        finally:
            conn.close()
        try:
            self.voidresp()
        except (ftplib.Error, OSError, EOFError):
            pass


def ftp(conf: dict) -> FTPS:
    f = FTPS(context=no_check(), timeout=30, encoding="utf-8")
    f.connect(conf["ip"], 990)
    f.login("bblp", conf["access_code"])
    f.prot_p()
    return f


def listing(f: FTPS, folder: str) -> list:
    """[(Name, Größe, Datum)] der Dateien in einem Ordner."""
    raw, now, out = bytearray(), datetime.now(), []
    f.read(f"LIST {folder}", raw.extend)
    for line in raw.decode("utf-8", "replace").splitlines():
        p = line.split(None, 8)
        if len(p) < 9 or p[5] not in MONTHS or p[0].startswith("d"):
            continue
        try:
            if ":" in p[7]:
                h, m = map(int, p[7].split(":"))
                dt = datetime(now.year, MONTHS[p[5]], int(p[6]), h, m)
                if dt > now + timedelta(days=1):
                    dt = dt.replace(year=now.year - 1)
            else:
                dt = datetime(int(p[7]), MONTHS[p[5]], int(p[6]))
            out.append((p[8].rsplit("/", 1)[-1], int(p[4]), dt))
        except ValueError:
            continue
    return out


def plain(name: str) -> str:
    """Zum Vergleichen: ohne Endung, Leer- und Sonderzeichen (der Drucker ersetzt manche Zeichen im Dateinamen)."""
    return re.sub(r"[\W_]+", "", re.sub(r"(\.gcode)?\.3mf$", "", name.lower()))


def find_file(f: FTPS, name: str):
    """Druckdatei zum laufenden Druck: genau passend vor ähnlich, neueste zuerst."""
    want, cands = plain(name), []
    for folder in ("/cache", "/", "/model"):
        try:
            files = listing(f, folder)
        except (ftplib.Error, OSError, EOFError):
            continue
        for fn, size, dt in files:
            if fn.lower().endswith(".3mf") and want and plain(fn).startswith(want) and datetime.now() - dt < timedelta(days=3):
                cands.append((plain(fn) != want, -dt.timestamp(), folder.rstrip("/") + "/" + fn, size))
    return sorted(cands)[0][2:] if cands else None


# ---------------------------------------------------------------- Filament Manager
class ServerError(Exception):
    pass


def post(conf: dict, path: str, data=None, raw=None, size: int = 0, timeout: int = 60) -> dict:
    head = {"X-FM-Relay": conf.get("token", ""), "User-Agent": f"spoolory-pi/{VERSION}",
            "Content-Type": "application/octet-stream" if raw is not None else "application/json"}
    if raw is not None:
        head["Content-Length"] = str(size)
    req = urllib.request.Request(conf["server"] + path, data=raw if raw is not None else json.dumps(data).encode(), headers=head, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as e:
        try:
            msg = json.loads(e.read()).get("error") or ""
        except ValueError:
            msg = ""
        raise ServerError(msg or f"Fehler {e.code}") from None
    except (urllib.error.URLError, OSError, ValueError) as e:
        raise ServerError(f"nicht erreichbar ({getattr(e, 'reason', e)})") from None


def checks(conf: dict, pr: Printer) -> dict:
    """Selbsttest. Das Ergebnis sieht man hier und im Filament Manager."""
    out = {"server": {"ok": True, "info": ""}, "mqtt": {"ok": pr.connected, "info": pr.error},
           "status": {"ok": pr.full, "info": pr.snapshot().get("gcode_state", "")}}
    try:
        f = ftp(conf)
        try:
            n, seen = 0, False
            for folder in ("/", "/cache"):
                try:
                    n, seen = n + sum(x[0].lower().endswith(".3mf") for x in listing(f, folder)), True
                except (ftplib.Error, OSError, EOFError):
                    pass
            out["ftp"] = {"ok": seen, "info": f"{n} Druckdateien" if seen else "Keine Speicherkarte im Drucker?"}
        finally:
            f.close()
    except (ftplib.Error, OSError, EOFError) as e:
        out["ftp"] = {"ok": False, "info": f"nicht lesbar ({e})"[:150]}
    units = (pr.snapshot().get("ams") or {}).get("ams") or []
    chips = sum(1 for u in units for t in u["tray"] if str(t.get("tray_uuid") or "").strip("0"))
    out["ams"] = {"ok": bool(units), "info": f"{len(units)} AMS, {chips} Bambu-Spulen erkannt" if units else "Kein AMS gefunden (nicht schlimm)"}
    return out


NAMES = {"server": "Filament Manager erreichbar", "mqtt": "Verbindung zum Drucker", "status": "Druckerstatus lesbar",
         "ftp": "Druckdateien lesbar (Speicherkarte/USB-Stick)", "ams": "AMS"}


def show(ch: dict) -> None:
    for k, v in ch.items():
        log(f"  {'✔' if v['ok'] else '✘'} {NAMES[k]}" + (f": {v['info']}" if v["info"] else ""))


def save(conf: dict) -> None:
    fd = os.open(str(CONF) + ".tmp", os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(conf, f, indent=2)
    os.replace(str(CONF) + ".tmp", CONF)


def load() -> dict:
    return json.loads(CONF.read_text(encoding="utf-8"))


# ---------------------------------------------------------------- Dauerbetrieb
def send_file(conf: dict, want: dict) -> bool:
    """Gewünschte Druckdatei vom Drucker holen und hochladen. False = liegt nicht auf der Karte."""
    f = ftp(conf)
    path = None
    try:
        hit = find_file(f, want["name"])
        if not hit or hit[1] > FILE_MAX:
            log(f"Druckdatei zu „{want['name']}“ nicht gefunden" if not hit else "Druckdatei ist zu groß")
            return False
        fd, path = tempfile.mkstemp(dir=HERE, suffix=".tmp3mf")          # auf die SD-Karte, nicht in den kleinen Arbeitsspeicher
        with os.fdopen(fd, "wb") as out:
            f.read(f"RETR {hit[0]}", out.write, FILE_MAX)
        size = os.path.getsize(path)
        if size != hit[1]:
            raise OSError(f"Datei unvollständig ({size} von {hit[1]})")
        with open(path, "rb") as src:
            post(conf, f"/api/relay/file/{want['id']}", raw=src, size=size, timeout=600)
        log(f"Druckdatei gesendet: {size / 1e6:.1f} MB")
        return True
    finally:
        f.close()
        if path:
            os.unlink(path)


def run() -> None:
    conf = load()
    for old in HERE.glob("*.tmp3mf"):
        old.unlink()
    log(f"Spoolory Pi {VERSION}: {conf['model']} -> {conf['server']}")
    pr, job = Printer(conf), {"busy": False, "missing": None, "done": set()}
    sent, sent_at, ch, ch_at, offline_at, told = "", 0.0, {}, 0.0, time.monotonic(), ""

    def work(want):
        try:
            if not send_file(conf, want):
                job["missing"] = want["id"]
            job["done"].add(want["id"])
        except (ServerError, ftplib.Error, OSError, EOFError, ValueError) as e:
            log("Druckdatei:", e)
            time.sleep(15)                              # beim nächsten Mal neu versuchen
        finally:
            job["busy"] = False

    while True:
        time.sleep(2)
        now = time.monotonic()
        if pr.connected:
            offline_at = now
        elif now - offline_at > 600:                    # neue IP-Adresse? Alle 10 Minuten nachsehen
            offline_at = now
            hit = next((p for p in discover() if p["serial"] == conf["serial"]), None)
            if hit and hit["ip"] != conf["ip"]:
                log("Drucker hat eine neue Adresse")
                conf["ip"] = hit["ip"]
                save(conf)
                pr.stop()
                pr = Printer(conf)
        if pr.full and pr.connected and (not ch_at or now - ch_at > 6 * 3600):
            ch, ch_at = checks(conf, pr), now
        st = pr.snapshot()
        cur = json.dumps(st, sort_keys=True)
        active = st.get("gcode_state") in ACTIVE
        if not (job["missing"] or (cur != sent and now - sent_at >= 4) or now - sent_at >= (12 if active else 30)):
            continue
        body = {"v": VERSION, "mqtt": pr.connected, "error": pr.error, "checks": ch}
        if pr.full and pr.connected:
            body["state"] = st
        if job["missing"]:
            body["missing"] = job["missing"]
        try:
            r = post(conf, "/api/relay/state", body, timeout=180)
        except ServerError as e:
            if str(e) != told:
                told = str(e)
                log("Filament Manager:", e)
            sent_at = now + 15                          # nicht drängeln
            continue
        if told:
            log("Filament Manager: wieder verbunden")
            told = ""
        sent, sent_at, job["missing"] = cur, time.monotonic(), None
        want = r.get("want")
        if isinstance(want, dict) and not job["busy"] and want.get("id") not in job["done"]:
            job["busy"] = True
            threading.Thread(target=work, args=(want,), daemon=True).start()


# ---------------------------------------------------------------- Einrichten
def ask(text: str, default: str = "") -> str:
    v = input(f"{text}{f' [{default}]' if default else ''}: ").strip()
    return v or default


def setup(args: dict) -> int:
    old = load() if CONF.exists() else {}
    conf = {"server": (args.get("server") or old.get("server") or "").rstrip("/"), "token": old.get("token", "")}
    if not re.fullmatch(r"https?://[A-Za-z0-9.:\[\]-]+", conf["server"]):
        log("Adresse des Filament Managers fehlt (--server https://...)")
        return 1
    log("\n1. Filament Manager suchen …")
    try:
        with urllib.request.urlopen(conf["server"] + "/api/auth_state", timeout=20) as r:
            json.loads(r.read())
        log(f"  ✔ {conf['server']} antwortet")
    except (OSError, ValueError) as e:
        log(f"  ✘ {conf['server']} antwortet nicht ({e}). Ist der Raspberry Pi mit dem Internet verbunden?")
        return 1

    log("\n2. Drucker suchen (bis zu 45 Sekunden, der Drucker muss eingeschaltet sein) …")
    found = discover()
    for i, p in enumerate(found, 1):
        log(f"  {i}) {p['model']} {p['name']} ({p['ip']})")
    if not found:
        log("  Kein Drucker gefunden. Raspberry Pi und Drucker müssen im selben WLAN sein (kein Gastnetz).\n"
            "  Du kannst die Daten auch von Hand eingeben. Sie stehen am Drucker in den Einstellungen (WLAN bzw. Gerät).")
        ip = ask("  IP-Adresse (leer = abbrechen)")
        if not ip:
            return 1
        p = {"ip": ip, "serial": ask("  Seriennummer").upper(), "model": ask("  Modell", "P1S")}
    elif len(found) == 1:
        p = found[0]
    else:
        n = ask("  Welcher Drucker? Nummer", "1")
        p = found[int(n) - 1 if n.isdigit() and 0 < int(n) <= len(found) else 0]
    conf.update(ip=p["ip"], serial=p["serial"], model=p["model"])

    log(f"\n3. Zugangscode des Druckers ({p['model']})\n"
        "  Er steht am Drucker in den Einstellungen unter WLAN bzw. Netzwerk („Access Code“, 8 Zeichen).\n"
        "  Er bleibt nur auf diesem Raspberry Pi.")
    pr = None
    for _ in range(5):
        conf["access_code"] = ask("  Zugangscode", old.get("access_code", "") if old.get("serial") == p["serial"] else "")
        pr, end = Printer(conf), time.monotonic() + 25
        while time.monotonic() < end and not pr.full and not pr.refused:
            time.sleep(0.5)
        if pr.full:
            break
        pr.stop()
        log("  ✘ Der Drucker lehnt den Code ab. Groß- und Kleinschreibung beachten." if pr.refused else
            "  ✘ Verbunden, aber der Drucker schickt keinen Status. Drucker einmal aus- und einschalten und neu versuchen." if pr.connected else
            "  ✘ Der Drucker antwortet nicht. Ist er an und im selben WLAN?")
    if not pr or not pr.full:
        log("  Abgebrochen. Du kannst die Installation jederzeit neu starten.")
        return 1

    log("\n4. Selbsttest …")
    ch = checks(conf, pr)
    show(ch)
    if not ch["ftp"]["ok"]:
        log("    Ohne lesbare Speicherkarte läuft alles außer dem genauen Verbrauch. Steck eine microSD-Karte bzw. einen USB-Stick\n"
            "    in den Drucker; der Raspberry Pi merkt es von selbst.")

    if args.get("code") or not conf["token"]:
        log("\n5. Mit deinem Konto verbinden …")
        code = args.get("code") or ""
        for _ in range(5):
            code = code or ask("  Verbindungscode aus dem Filament Manager (Einstellungen, „Drucker verbinden“)")
            try:
                r = post(conf, "/api/relay/pair", {"code": code, "id": hashlib.sha256(("spoolory" + conf["serial"]).encode()).hexdigest()[:16], "model": conf["model"]})
                conf["token"] = r["token"]
                break
            except ServerError as e:
                log("  ✘", e)
                code = ""
        else:
            pr.stop()
            return 1
        log("  ✔ verbunden")
    save(conf)
    try:
        post(conf, "/api/relay/state", {"v": VERSION, "mqtt": True, "error": "", "checks": ch, "state": pr.snapshot()}, timeout=180)
        log("  ✔ Erster Status ist angekommen")
    except ServerError as e:
        log("  ✘ Filament Manager:", e)
        return 1
    finally:
        pr.stop()
    return 0


def test() -> int:
    conf = load()
    pr, end = Printer(conf), time.monotonic() + 25
    while time.monotonic() < end and not pr.full and not pr.refused:
        time.sleep(0.5)
    ch = checks(conf, pr)
    try:
        post(conf, "/api/relay/state", {"v": VERSION, "mqtt": pr.connected, "error": pr.error, "checks": ch})
    except ServerError as e:
        ch["server"] = {"ok": False, "info": str(e)}
    pr.stop()
    show(ch)
    return 0 if all(ch[k]["ok"] for k in ("server", "mqtt", "status")) else 1


def main() -> int:
    a, args = sys.argv[1:], {}
    for k in ("server", "code"):
        if f"--{k}" in a and a.index(f"--{k}") + 1 < len(a):
            args[k] = a[a.index(f"--{k}") + 1]
    try:
        if "--einrichten" in a:
            return setup(args)
        if not CONF.exists():
            log("Noch nicht eingerichtet: python3 relay.py --einrichten")
            return 1
        if "--test" in a:
            return test()
        run()
        return 0
    except (KeyboardInterrupt, EOFError):
        log("\nAbgebrochen.")
        return 1


if __name__ == "__main__":
    sys.exit(main())
