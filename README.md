# Spoolory Pi

Ein kleiner Raspberry Pi liest deinen **Bambu-Lab-Drucker** in deinem WLAN mit und meldet die Drucke an den **Filament Manager**.
Danach siehst du jeden Druck live, und der Verbrauch wird von selbst von der richtigen Rolle abgezogen. Egal ob du vom PC oder vom Handy
druckst, und dein PC kann aus bleiben.

Du brauchst dafür ein Konto im Filament Manager (per Einladungslink).

## Was du brauchst

- **Raspberry Pi Zero 2 W** (jeder neuere Pi geht auch), Netzteil, microSD-Karte ab 8 GB
- einen PC mit Kartenleser, nur für die Einrichtung
- WLAN-Name und WLAN-Passwort. Der Pi Zero 2 W kann nur **2,4 GHz**. Kein Gastnetz.
- im Drucker eine microSD-Karte oder einen USB-Stick (ohne ist der Verbrauch ungenauer)

## Einrichten in 3 Schritten (etwa 20 Minuten)

### 1. Speicherkarte vorbereiten

1. [Raspberry Pi Imager](https://www.raspberrypi.com/software/) installieren und die microSD-Karte in den PC stecken.
2. Pi-Modell wählen, als Betriebssystem **Raspberry Pi OS Lite (64-bit)** (unter „Raspberry Pi OS (other)“).
3. In den Einstellungen des Imagers:
   - Hostname `spoolpi`
   - Benutzername und Passwort frei wählen und gut merken
   - WLAN-Name und Passwort, Land DE
   - **SSH einschalten**, mit Passwort-Anmeldung
4. Schreiben lassen. Achtung: Die Karte wird dabei komplett gelöscht.

### 2. Raspberry Pi starten

1. Karte einstecken, Strom anschließen, etwa 5 Minuten warten.
2. Am PC die **PowerShell** (Mac: Terminal) öffnen und verbinden, mit deinem Benutzernamen statt `name`:

   ```
   ssh name@spoolpi.local
   ```

3. Mit `yes` bestätigen und das Passwort eingeben. Beim Tippen sieht man nichts.

### 3. Befehl einfügen

1. Im Filament Manager: **Einstellungen → Drucker verbinden → Einrichtung starten**.
2. Den angezeigten Befehl kopieren und in der PowerShell einfügen. Dein persönlicher Code steckt schon drin. Er sieht so aus:

   ```
   curl -fsSL https://spoolory.app/pi/install.sh | bash -s -- DEIN-CODE
   ```

3. Das Skript sucht deinen Drucker und fragt nach dem **Zugangscode** (am Drucker unter WLAN bzw. Netzwerk, „Access Code“).
4. Es testet alles selbst. Bei „Fertig!“ erscheint der Drucker im Filament Manager.

Statt von `spoolory.app` kannst du das Skript auch von hier laden:

```
curl -fsSL https://raw.githubusercontent.com/Stiirling/spoolory-pi/main/install.sh | bash -s -- DEIN-CODE
```

## Datenschutz

| Bleibt auf deinem Pi | Geht an den Filament Manager |
|---|---|
| Zugangscode, IP-Adresse und Seriennummer des Druckers | Druckfortschritt, AMS-Belegung, Druckermodell |
| | Druckdatei des laufenden Drucks (wird nach dem Auswerten gelöscht) |

- Der Drucker wird **nur gelesen, nie gesteuert**. Das Skript nimmt keine Befehle entgegen.
- Am Router muss nichts geöffnet werden.
- Es aktualisiert sich nicht von selbst. Gibt es eine neue Version, steht das im Filament Manager.

## Hilfe

Alles prüfen: `python3 ~/spoolory/relay.py --test`

| Problem | Lösung |
|---|---|
| Drucker wird nicht gefunden | Drucker einschalten. Pi und Drucker müssen im selben WLAN sein, kein Gastnetz. |
| `spoolpi.local` nicht gefunden | Noch ein paar Minuten warten, sonst die IP-Adresse aus dem Router nehmen. |
| Zugangscode falsch | Groß- und Kleinschreibung beachten. |
| Druckdateien nicht lesbar | microSD-Karte bzw. USB-Stick in den Drucker stecken. |
| Protokoll ansehen | `journalctl -u spoolory-pi -n 50` |
| Aktualisieren | `bash ~/spoolory/install.sh` |
| Entfernen | `bash ~/spoolory/install.sh --entfernen` |

## Geräte

Getestet mit dem H2D. P1S, P1P, X1, A1, P2S, H2S, H2C und H3C sollten gehen, weil sie dieselben Schnittstellen haben. Neue AMS-Arten
(AMS HT, AMS 3H) werden noch nicht ausgewertet.

Kein offizielles Produkt von Bambu Lab.
