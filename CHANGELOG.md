# Changelog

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
