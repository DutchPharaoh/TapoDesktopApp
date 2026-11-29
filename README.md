# TapoDesk

Onofficiële Windows-desktopapp voor je TP-Link Tapo-camera's. Je logt in met je TP-Link ID (hetzelfde account als in de Tapo-app). Daarna kun je:

- **al je apparaten** bekijken (camera's bovenaan, stekkers, lampen en hubs eronder, met online-status);
- **live meekijken** in HD of SD, met geluid, momentopnames, volledig scherm (dubbelklik; Esc of F11 om terug te gaan) en automatisch opnieuw verbinden;
- **privacymodus** zien en aan/uit zetten;
- **draaien/kantelen en standpunten** gebruiken op camera's die dat kunnen (C200, C210, C500 …);
- **SD-kaartopnames afspelen** via een kalender (dagen met opnames zijn gemarkeerd), een lijst per dag (nieuwste bovenaan, met het soort gebeurtenis: persoon, huisdier, voertuig …) en een tijdlijn zoals in de app. Klik op de tijdlijn om vanaf dat moment af te spelen, scroll om in te zoomen;
- **SD-opnames opslaan** als `.ts`, of als `.mp4` als `ffmpeg` op je pc staat;
- **Tapo Care-cloudclips** bekijken in dezelfde opzet (kalender, nieuwste bovenaan, soort gebeurtenis, tijdlijn) met miniaturen, en als MP4 opslaan.

Alles loopt via de Tapo-cloud, net als de app. Het werkt dus ook als je pc niet op hetzelfde netwerk als de camera's zit, en je hebt geen apart camera-account of RTSP nodig.

## Installeren

### Optie A: kant-en-klare .exe (aanbevolen)

1. Download `TapoDesk-windows.zip` bij de nieuwste versie onder **Releases**.
2. Pak de zip uit naar een vaste map (bijvoorbeeld `C:\Programma's\TapoDesk`) en start `TapoDesk.exe`.

De zip wordt automatisch door GitHub Actions gebouwd bij elke versietag (`v*`). Bij elke push naar `main` staat een testbuild onder **Actions → Build Windows app → TapoDesk-windows**.

Windows SmartScreen kan waarschuwen omdat de exe niet digitaal ondertekend is. Kies dan *Meer informatie → Toch uitvoeren*.

### Optie B: zelf bouwen op je pc

Je hebt [Python 3.12](https://www.python.org/downloads/windows/) nodig (vink *Add python.exe to PATH* aan).

- `run.bat`: start de app direct vanuit de broncode. De eerste keer installeert hij de benodigdheden.
- `build.bat`: bouwt `dist\TapoDesk\TapoDesk.exe`.

## Inloggen

- Vul je TP-Link-e-mailadres en wachtwoord in. Laat *Regio* op **Automatisch** staan; voor Nederland wordt dat *Europa (euw1)*.
- Staat tweestapsverificatie aan, dan stuurt TP-Link een code naar je e-mail. Die vul je in het tweede scherm in.
- Je krijgt waarschijnlijk een mail “We noticed a new login” van TP-Link. Het nieuwe apparaat heet **TapoDesk (Windows)**.
- Je wachtwoord wordt **niet** opgeslagen. TapoDesk bewaart alleen het sessietoken, versleuteld met Windows DPAPI (alleen jouw Windows-account op deze pc kan het lezen), in `%APPDATA%\TapoDesk\session.bin`. Met *Uitloggen* wordt het verwijderd.

## Goed om te weten

- **Onofficieel.** TP-Link heeft geen openbare API. TapoDesk gebruikt de bibliotheek [ontapo](https://github.com/noriellecruz/ontapo) (MIT-licentie), die het protocol van de Android-app heeft nagebouwd. Als TP-Link iets aan hun servers verandert, kan (een deel van) de app ineens stoppen met werken. Gebruik hem alleen met je eigen account en camera's.
- **Tapo Care** volgt de Tapo Care-API zoals open-sourceprojecten die beschrijven (`tapo-cli`, `tp-link-tapo-connect`). Krijg je *“Tapo Care niet beschikbaar”* terwijl je wel een abonnement hebt, kijk dan in het logbestand (zie hieronder).
- **Eén opname tegelijk.** Een camera speelt maar één SD-opname tegelijk af. Kijk je in de Tapo-app ook naar een opname, dan meldt TapoDesk dat de camera bezet is. Live beeld heeft daar geen last van.
- **Overige instellingen** (detectie, meldingen, nachtzicht …) en terugpraten (two-way audio) zitten er nog niet in; daarvoor gebruik je de Tapo-app.
- **Geluid**: Tapo-camera's sturen G.711-audio met een eigen streamtype dat standaardspelers niet kennen. TapoDesk zet dat tijdens het afspelen om. Hoor je bij een bepaald model niets, gebruik dan *Apparaatinfo → Stream-diagnose* en voeg de uitkomst toe aan een issue.
- Opnames en momentopnames worden standaard opgeslagen in `Video's\TapoDesk`.

## Problemen oplossen

- Logbestand: `%APPDATA%\TapoDesk\tapodesk.log`. Hier staan geen wachtwoorden of tokens in.
- Lukt het live beeld niet, probeer dan **SD (sneller)** of klik op *Opnieuw verbinden*. Bij “offline of in privacymodus” staat de camera echt uit, of staat de privacymodus aan.
- Wordt je steeds uitgelogd: log uit en weer in. Een verlopen sessie wordt automatisch ververst zolang het refresh-token geldig is.

## Voor ontwikkelaars

```
tapodesk/
  cloud.py        login/MFA, regio, apparatenlijst, relay-streams (bovenop ontapo)
  tapocare.py     Tapo Care-clips: lijst, download, AES-128-CBC-ontsleuteling
  tsaudio.py      zet Tapo's G.711-audio (streamtype 0x90/0x91, die FFmpeg niet kent) om naar LPCM
  mediabridge.py  lokale HTTP-server (127.0.0.1 + geheime URL) die relay-chunks aan Qt's mediaspeler geeft
  asyncrunner.py  asyncio-loop in een achtergrondthread, resultaten terug op de Qt-thread
  storage.py      paden, DPAPI-versleutelde sessie, instellingen
  ui/             PySide6-interface (login, hoofdvenster, live, SD, cloud, tijdlijn)
tests/            unittests met nep-HTTP + end-to-end UI-test met een nep-account
```

Tests: `pip install -r requirements.txt pytest pytest-asyncio` en daarna `python -m pytest`.
