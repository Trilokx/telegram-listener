# Overstapdraaiboek: oude draaiende stack naar deze repository

Voor een eenmalige overstap op één host. De oude gateway heeft zijn
Telegram-sessie alleen nog in het geheugen: **zodra die stopt, is de oude
verbinding weg.** Alles vóór stap 2 kan zonder risico; daarna kun je niet terug
naar de oude verbinding.

Vul eerst de namen van de oude containers in (`docker ps`):

```bash
OLD_GATEWAY=<naam oude gateway>
OLD_PIPELINE=<naam oude pipeline>
R="${TL_RUNTIME_DIR:-$HOME/.local/state/telegram-listener}"
```

## Wat je verliest ten opzichte van de oude stack

- Geen beheerbot (kanalen beheren via chat). Beheer loopt via de REST API of
  `intel-mcp`.
- Geen digestbestanden op schijf. De digest is hier de briefing
  (`GET /briefing/{group}`, of per Telegram-bot als die is ingesteld).

## 1. Voorbereiden (oude stack blijft draaien)

1. Werk een checkout van `main` bij op een vaste plek (geen tijdelijke
   worktree). Controleer eerst met `git status -sb` op lokale commits.
2. `./scripts/init_runtime.sh` vult alleen aan wat ontbreekt. Controleer dat
   `$R/config/groups.yaml`, `$R/db/intelligence.db` en `$R/gateway/config.json`
   de bedoelde bestanden zijn.
3. Leg de kanaallijst opnieuw vast en vergelijk het aantal met
   `$R/gateway/config.json`. Een verschil eerst verwerken in dat bestand.

   ```bash
   (umask 077; curl -sf http://127.0.0.1:8003/channels > "$R/channels-$(date +%Y%m%d-%H%M).json")
   ```

4. **Jij:** maak `$R/.env` (`chmod 600`) op basis van `.env.example`:
   - nieuwe `GATEWAY_API_TOKEN` en `INTEL_API_TOKEN` (`openssl rand -hex 32`);
   - nieuwe OpenRouter-key en, voor briefings, een nieuw bot-token (BotFather
     `/revoke`) met chat-ID; trek de oude in;
   - `TELEGRAM_API_ID`, `TELEGRAM_API_HASH`, `TELEGRAM_PHONE`
     (van <https://my.telegram.org>);
   - `HOST_UID` en `HOST_GID` (`id -u`, `id -g`).
5. Controleren en alvast bouwen. Dit raakt de oude stack niet: de
   projectnaam en images zijn anders.

   ```bash
   dc() { docker compose --env-file "$R/.env" "$@"; }
   dc config -q && dc build
   ```

Let op: bij de eerste scoringsronde worden ook de nog onverwerkte berichten uit
de databasekopie beoordeeld. Dat zijn betaalde modelaanroepen, begrensd door
`LLM_DAILY_BUDGET_USD`.

## 2. Omschakelen (hierna geen weg terug naar de oude verbinding)

```bash
docker stop "$OLD_PIPELINE" "$OLD_GATEWAY"   # niet verwijderen
dc up -d gateway
curl -s http://127.0.0.1:8003/health          # 200, "disconnected"
```

Geeft `/health` een 503 met `config_missing` of `config_unreadable`, los dat
eerst op.

## 3. Eenmalig inloggen (jij)

```bash
set -a; . "$R/.env"; set +a
curl -s -X POST http://127.0.0.1:8003/setup/request-code \
  -H "Authorization: Bearer $GATEWAY_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d "{\"phone\": \"$TELEGRAM_PHONE\"}"
# neem phone_code_hash over uit het antwoord en de code uit Telegram
read -r PHONE_CODE_HASH; read -rs LOGIN_CODE
curl -s -X POST http://127.0.0.1:8003/setup/verify-code \
  -H "Authorization: Bearer $GATEWAY_API_TOKEN" \
  -H "Content-Type: application/json" \
  -d "{\"code\": \"$LOGIN_CODE\", \"phone_code_hash\": \"$PHONE_CODE_HASH\"}"
```

Bij tweestapsverificatie: vraag opnieuw een code aan en stuur bij `verify-code`
ook `password` mee. Plak code of wachtwoord nergens anders.

Start daarna de pipeline:

```bash
dc up -d intel-pipeline
curl -sf http://127.0.0.1:8003/health/ready
curl -sf http://127.0.0.1:8005/health/ready
```

## 4. Bewijs: een nieuw bericht komt binnen en wordt verwerkt

1. Noteer de tellingen: `stats()` hieronder.
2. Wacht op (of plaats zelf) een bericht van minstens 20 tekens in een gevolgd
   kanaal dat door de filters komt.
3. Binnengekomen: `dc logs --since 10m gateway` toont `Forwarded message`, en
   het totaal in `stats` is opgelopen.
4. Verwerkt: draai de scoring en bekijk de briefing van de groep van dat
   kanaal.

```bash
stats() { curl -s http://127.0.0.1:8005/stats -H "Authorization: Bearer $INTEL_API_TOKEN"; echo; }
stats
curl -s -X POST http://127.0.0.1:8005/run/classify -H "Authorization: Bearer $INTEL_API_TOKEN"
curl -s "http://127.0.0.1:8005/briefing/<groep>?hours=1" -H "Authorization: Bearer $INTEL_API_TOKEN"
```

Met een grote achterstand of een bereikt dagbudget kan het nieuwe bericht pas
in een latere ronde aan de beurt komen.

## 5. Bewijs na herstart

```bash
dc restart gateway intel-pipeline
sleep 60
curl -sf http://127.0.0.1:8003/health/ready && curl -sf http://127.0.0.1:8005/health/ready
```

Beide moeten slagen **zonder opnieuw inloggen**. Herhaal daarna stap 4 met een
nieuw bericht.

## 6. Opruimen (pas na stap 5)

- `docker rm "$OLD_PIPELINE" "$OLD_GATEWAY"`. Bewaar de oude images.
- Telegram → Instellingen → Apparaten: beëindig de oude sessie (niet de nieuwe).
- Werk de MCP-clientconfiguratie bij: nieuwe tokens, pad naar deze checkout en
  `TELEGRAM_INTEL_ROOT=$R`.

## Terugdraaien

- **Vóór stap 2:** er is niets veranderd aan de draaiende stack.
- **Na stap 2:** de oude containers opnieuw starten werkt niet; hun sessie en
  gekoppelde hostmappen bestaan niet meer. Terug betekent:
  1. `dc stop` (runtime-map en sessie blijven staan);
  2. liever de fout hier herstellen en `dc up -d` draaien. De ingelogde sessie
     blijft bruikbaar;
  3. moet het toch de oude versie zijn: bouw die uit je eigen archief tegen een
     **kopie** van de runtime-map en log opnieuw in. Dit is niet getest.
- **Database terugzetten:** `dc stop intel-pipeline`, zet de huidige database
  opzij (niet verwijderen) en kopieer de archiefkopie naar
  `$R/db/intelligence.db`. Berichten van na die kopie ontbreken dan.

## Bekende grens

`/health` meldt een database die tijdens het draaien verdwijnt. Start je de
pipeline daarna opnieuw, dan maakt hij een lege database aan. Controleer na
zo'n fout dus eerst `$R/db/` voordat je herstart.
