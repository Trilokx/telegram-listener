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
2. `./scripts/init_runtime.sh` vult alleen aan wat ontbreekt. Gebruik hier
   **niet** `--new-database`. Controleer dat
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
   - `HOST_UID` en `HOST_GID` (`id -u`, `id -g`);
   - **scoring uit**, met deze twee regels:

     ```text
     LLM_DAILY_BUDGET_USD=0.000001
     LLM_SCORE_STOP_USD=0.000001
     ```

     Elke modelaanroep past dan niet in het budget en wordt niet gedaan.
5. Controleren en alvast bouwen. Dit raakt de oude stack niet: de
   projectnaam en images zijn anders.

   ```bash
   dc() { docker compose --env-file "$R/.env" "$@"; }
   dc config -q && dc build
   dc config | grep -E 'LLM_(DAILY_BUDGET|SCORE_STOP)'   # beide 0.000001
   ```

Ga niet verder als die laatste regel iets anders toont (een variabele in je
shell gaat vóór `.env`).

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

Dit kost niets zolang scoring uit staat.

1. Noteer de tellingen (`stats` hieronder) en de tijd:
   `SINCE=$(date -u +%Y-%m-%dT%H:%M:%S)`.
2. Wacht op (of plaats zelf) een bericht van minstens 20 tekens in een gevolgd
   kanaal dat door de filters komt.
3. Binnengekomen: `dc logs --since 10m gateway` toont `Forwarded message`, en
   het totaal in `stats` is opgelopen.
4. Verwerkt: `run/classify` voegt het bericht zonder modelaanroep toe aan een
   verhaal. De teller `count` van `stories` sinds `$SINCE` is groter dan nul.

```bash
stats() { curl -s http://127.0.0.1:8005/stats -H "Authorization: Bearer $INTEL_API_TOKEN"; echo; }
stats
curl -s -X POST http://127.0.0.1:8005/run/classify -H "Authorization: Bearer $INTEL_API_TOKEN"
curl -s "http://127.0.0.1:8005/stories?since=$SINCE&limit=500" \
  -H "Authorization: Bearer $INTEL_API_TOKEN" | python3 -c 'import json,sys; print(json.load(sys.stdin)["count"])'
```

De briefing toont alleen beoordeelde berichten en blijft dus leeg tot scoring
aan staat (stap 7).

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

## 7. Scoring aanzetten (alleen als jij dat wilt)

Eerst de achterstand overslaan. Dat markeert alle onverwerkte berichten (uit de
databasekopie én wat sinds de overstap binnenkwam) als afgehandeld. Er wordt
niets verwijderd en er gaat niets naar het model. Ze komen niet in briefings.

```bash
dc stop intel-pipeline
dc run --rm --no-deps intel-pipeline python skip_backlog.py          # alleen tellen
dc run --rm --no-deps intel-pipeline python skip_backlog.py --apply
```

Haal daarna de twee `LLM_`-regels uit `.env` (standaard: 0.05 en 0.045 USD per
dag) en start: `dc up -d intel-pipeline`. Controleer de briefing na de volgende
ronde met `curl -s "http://127.0.0.1:8005/briefing/<groep>?hours=24"` en
dezelfde `Authorization`-header.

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
  `$R/db/intelligence.db` en start met `dc up -d intel-pipeline`. Berichten van
  na die kopie ontbreken dan.

Ontbreekt de database, dan maakt de pipeline geen nieuwe aan en blijft
`/health` op 503 tot je hem hebt teruggezet en de pipeline hebt herstart.
