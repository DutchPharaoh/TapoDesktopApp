# Changelog

## v1.1.0 (2026-11-29)

- SD-kaart: nieuwste opnames bovenaan.
- SD-kaart: elke opname krijgt het juiste label zoals in de Tapo-app (Persoon, Huisdier, Voertuig, Lijnoverschrijding, …) in plaats van altijd "Beweging"; met kleuren in de lijst en op de tijdlijn, en een samenvatting per dag.
- Cloudvideo's (Tapo Care) in dezelfde opzet als de SD-kaart: kalender met dagen waarop clips zijn, lijst van nieuw naar oud met het juiste label per clip, tijdlijn en speler.
- Opgeslagen cloudclips krijgen het soort gebeurtenis in de bestandsnaam.

## v1.0.0 (2026-11-29)

Eerste stabiele versie.

- Inloggen met TP-Link ID, inclusief tweestapsverificatie (code via de Tapo-app of e-mail); sessie versleuteld opgeslagen met Windows DPAPI.
- Apparatenlijst met online-status; camera's, stekkers, lampen en hubs.
- Live beeld (HD/SD) met geluid, momentopname, volledig scherm, automatisch opnieuw verbinden en voortgangsmeldingen.
- Draaien/kantelen en standpunten.
- Privacymodus tonen en aan/uit zetten.
- SD-kaart: kalender, opnamelijst, tijdlijn met zoomen/klikken, afspelen met geluid en opslaan (.ts, of .mp4 met ffmpeg).
- Tapo Care: cloudclips met miniaturen, afspelen en opslaan als MP4.
- Geluid: Tapo's G.711 (PCMA/PCMU, 8/16 kHz, streamtype 0x90/0x91) wordt live omgezet naar LPCM.
- Stream-diagnose met ingebouwde geluidstest.
- Snelle opstart van streams (~3 s in plaats van ~30 s).
