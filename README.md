# AWS Lambda: generátor PDF faktúr

Samostatná ukážka pre univerzitný projekt: lokálny klient zavolá AWS Lambda, funkcia overí fiktívne fakturačné údaje, vypočíta sumy a vráti jednostranové PDF. Klient uloží PDF do `output/`. Súbežné volania a ich čas trvania sa dajú sledovať v CloudWatch.

Ukážka je postavená na príbehu fiktívnej firmy, ktorá fakturuje nárazovo: jedenásť mesiacov v roku takmer ticho, na konci účtovného obdobia stovky faktúr naraz. Presne na tomto profile záťaže sa dajú ukázať dve vlastnosti serverless modelu, a každej z nich zodpovedá jedno demo:

| Demo | Otázka | Čo spustiť |
|---|---|---|
| **A — studený a teplý štart** | Čo stojí to, že server medzi faktúrami neexistuje? | `web_server.py` a stránka v prehliadači |
| **B — správanie pri špičke** | Čo sa stane, keď príde 200 faktúr naraz? | `loadtest.py` proti Lambde a proti `baseline/` |

Obe demá merajú **ten istý kód**. Funkcia `src/invoice.py` beží aj v Lambde, aj v klasickom serveri v `baseline/`, takže každý rozdiel v číslach vychádza z modelu behu, nie z aplikačnej logiky.

## Ako je ukážka poskladaná

| Súbor | Úloha |
|---|---|
| `src/invoice.py` | Validácia, výpočet DPH a vykreslenie PDF. Žiadne závislosti. |
| `src/handler.py` | Lambda handler. K faktúre pridáva telemetriu vykonávacieho prostredia (`meta`). |
| `main.py` | Lokálny klient: `invoke_invoice`, vytvorenie boto3 klienta, hromadné generovanie. |
| `web_server.py`, `web/index.html` | Demo A: stránka, ktorá farebne odlišuje jednotlivé vykonávacie prostredia. |
| `baseline/server.py`, `baseline/Dockerfile` | Demo B: klasický vždy bežiaci server s rovnakou logikou. |
| `loadtest.py` | Demo B: burst, percentily, histogram latencií a CSV. |
| `template.yaml` | Funkcia, log group, IAM rola a CloudWatch dashboard. |

### Telemetria `meta`

Každá odpoveď funkcie obsahuje blok `meta`, bez ktorého by demá neboli viditeľné:

| Pole | Význam |
|---|---|
| `instance_id` | Náhodné ID vytvorené pri inicializácii prostredia. Rovnaká hodnota = to isté prostredie obslúžilo obe volania. |
| `cold_start` | `true` iba pri prvom volaní v danom prostredí. |
| `init_ms` | Čas od importu modulu po vstup do handlera. Smerodajnú hodnotu uvádza `Init Duration` v CloudWatch logu; `init_ms` je tá časť, ktorú vie zmerať náš vlastný kód. |
| `duration_ms` | Čas spracovania faktúry. |
| `invocations` | Koľkokrát toto prostredie už odpovedalo. |

Voliteľné pole požiadavky `simulate_io_ms` (0 až 5000) zastupuje volanie ERP alebo platobnej brány, ktoré by skutočná fakturačná služba robila. Predvolene je nula, takže demo A meria iba cold start. Demo B ho nastaví na 200 ms, aby bolo vidieť, ako sa requesty radia do frontu.

Funkcia nemá webový backend, databázu ani závislosti tretích strán. PDF vytvára štandardná knižnica Pythonu. Docker nie je potrebný na `sam build` ani na nasadenie tejto ukážky; nepoužívajte prepínač `--use-container`. Docker potrebujete iba na porovnávací server v deme B, a aj ten sa dá spustiť priamo cez `python baseline/server.py`. Boto3 sa inštaluje iba pre lokálneho klienta. SAM môže pri nasadení uložiť balíček do S3, ale S3 nie je súčasťou behu aplikácie. [Zostavenie v SAM](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/serverless-sam-cli-using-build.html), [nasadenie v SAM](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/deploying-options.html)

## Prerekvizity

- AWS účet a nakonfigurované prihlasovacie údaje pre región `eu-north-1`.
- AWS SAM CLI a Python 3.14 na lokálnom počítači.
- Na nasadenie oprávnenia pre CloudFormation, Lambda, IAM, CloudWatch a artefakty SAM v S3. Pri `sam deploy --guided` potvrďte vytvorenie IAM roly zo šablóny.
- Na samotné spustenie klienta stačí oprávnenie `lambda:InvokeFunction` obmedzené na funkciu `invoice-pdf-generator`. V príklade nahraďte `<ACCOUNT_ID>` číslom svojho AWS účtu:

```json
{
  "Version": "2012-10-17",
  "Statement": [{
    "Effect": "Allow",
    "Action": "lambda:InvokeFunction",
    "Resource": "arn:aws:lambda:eu-north-1:<ACCOUNT_ID>:function:invoice-pdf-generator"
  }]
}
```

[Oprávnenia Lambda API](https://docs.aws.amazon.com/lambda/latest/dg/lambda-api-permissions-ref.html) vysvetľujú obmedzenie akcie na ARN funkcie. Používajte iba fiktívne zákaznícke údaje; tento PDF výstup nie je právne použiteľná faktúra.

## Nasadenie

Z koreňa repozitára prejdite do samostatného adresára ukážky:

```sh
cd aws_invoice
sam validate --lint
sam build
sam deploy --guided --region eu-north-1
```

Pri prvom nasadení zadajte názov stacku `invoice-pdf-demo`, región `eu-north-1`, povoľte vytvorenie IAM roly a uložte nastavenia SAM. Po dokončení má stack obsahovať funkciu `invoice-pdf-generator`, log group `/aws/lambda/invoice-pdf-generator` s retenciou sedem dní a dashboard `invoice-pdf-demo-invoice-pdf`. [Postup nasadenia SAM](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/using-sam-cli-deploy.html)

## Spustenie jedného PDF

Z adresára `aws_invoice/` pripravte lokálne prostredie a spustite klienta:

```sh
python3.14 -m venv .venv
.venv/bin/python -m pip install -r client-requirements.txt
AWS_DEFAULT_REGION=eu-north-1 .venv/bin/python main.py
```

Klient odošle fiktívnu faktúru s dvoma konzultáciami a jednou analýzou. Vypíše cestu k súboru `output/invoice-<ID>.pdf`; PDF otvorte v prehliadači a skontrolujte celkovú sumu **EUR 133.71**. Iné meno funkcie sa dá nastaviť cez `INVOICE_LAMBDA_NAME`; predvolená hodnota je `invoice-pdf-generator`.

## Demo A: studený a teplý štart

Na spustenie webovej ukážky použite rovnaké virtuálne prostredie a AWS prihlasovacie údaje ako pri lokálnom klientovi:

```sh
AWS_DEFAULT_REGION=eu-north-1 .venv/bin/python web_server.py
```

Otvorte `http://127.0.0.1:8000`, zadajte fiktívne meno zákazníka a počty služieb a stlačte **Generate PDF with Lambda**.

Pod formulárom pribudne riadok za každé volanie. **Farebný prúžok vľavo označuje vykonávacie prostredie**, ktoré faktúru vytvorilo:

- červený odznak **Cold** znamená, že prostredie muselo vzniknúť; riadok ukazuje `init_ms`,
- zelený odznak **Warm** znamená, že AWS použil existujúce prostredie, a uvádza, koľkýkrát už odpovedalo,
- **rovnaká farba = ten istý kontajner.** Keď sa po pauze objaví nová farba, AWS predchádzajúce prostredie zahodil.

Tlačidlo **Burst** odošle zvolený počet volaní naraz; vedľa neho sa dá prepnúť veľkosť **10, 25 alebo 50**. V zozname sa objaví niekoľko rôznych farieb súčasne, pretože jedno prostredie obsluhuje vždy len jednu požiadavku. Počítadlo **Environments** v hlavičke je priamym dôkazom horizontálneho škálovania.

Nad zoznamom volaní je **graf súbežných vykonávaní v čase**. Po stlačení Burst krivka vyskočí z nuly — toľko volaní bežalo v danom okamihu súčasne, a nikto to nenakonfiguroval. Veľké číslo v záhlaví grafu je špička, teda najvyššia nameraná súbežnosť. Keď burst doznie, krivka sa vráti na nulu: to je *scale to zero*, stav, v ktorom nebeží nič a neplatí sa nič. Oranžové značky pod osou označujú studené štarty, takže je vidieť aj to, koľko prostredí muselo pre danú špičku vzniknúť od nuly. Najväčší kontrast dá veľkosť 50 spustená hneď po vynútenom studenom štarte; druhý beh tej istej veľkosti už bude mať značiek podstatne menej.

Os X grafu meria **čas odozvy z prehliadača**, nie `Duration` Lambdy. Krivka je preto o niečo širšia než metrika `ConcurrentExecutions` v CloudWatch, pretože zahŕňa aj lokálny server a sieť. Tvar špičky je rovnaký a práve ten je pointou; absolútnu šírku berte z CloudWatch.

### Vynútenie studeného štartu pred prezentáciou

AWS negarantuje, kedy teplé prostredie zahodí, takže cold start sa nedá vyvolať čakaním. Spoľahlivý spôsob je zmeniť konfiguráciu funkcie — tým sa všetky existujúce prostredia zahodia a ďalšie volanie je zaručene studené:

```sh
aws lambda update-function-configuration \
  --function-name invoice-pdf-generator \
  --region eu-north-1 \
  --environment "Variables={COLD_START_EPOCH=$(date +%s)}"
```

Pred ďalším volaním počkajte, kým sa konfigurácia prejaví:

```sh
aws lambda wait function-updated-v2 \
  --function-name invoice-pdf-generator --region eu-north-1
```

Rovnakú premennú vie nastaviť aj parameter `ColdStartEpoch` v šablóne, ak uprednostníte `sam deploy`.

Lokálny Python server podáva stránku a používa boto3 na volanie Lambda funkcie. AWS prihlasovacie údaje zostávajú na vašom počítači a neposielajú sa do prehliadača. PDF cestuje v JSON odpovedi ako Base64, aby stránka vedela zobraziť telemetriu vedľa odkazu na stiahnutie. Táto ukážka nepridáva API Gateway, Function URL, S3 ani ďalšie AWS zdroje. Server zastavíte pomocou **Ctrl+C**.

### Smoke check — overenie po nasadení

Neplatný vstup overíte priamym synchrónnym volaním tej istej funkcie z `aws_invoice/`. Neznáme SKU má vrátiť `ok: false` a `error.code: invalid_invoice`:

```sh
.venv/bin/python - <<'PY'
import json
from datetime import date
import boto3

payload = {
    "invoice_id": "INVALID-DEMO",
    "issue_date": date.today().isoformat(),
    "customer_name": "University Demo Customer",
    "items": [{"sku": "unknown", "quantity": 1}],
}
client = boto3.client("lambda", region_name="eu-north-1")
response = client.invoke(
    FunctionName="invoice-pdf-generator",
    InvocationType="RequestResponse",
    Payload=json.dumps(payload).encode("utf-8"),
)
result = json.load(response["Payload"])
print(result)
assert result == {"ok": False, "error": {"code": "invalid_invoice"}}
PY
```

Táto očakávaná validačná odpoveď nezvyšuje metriku Lambda `Errors`, pretože handler chybu spracoval. Metrika `Invocations` započíta aj toto volanie.

## Demo B: správanie pri špičke

Demo porovná dva spôsoby nasadenia **tej istej fakturačnej logiky**. Najprv klasický vždy bežiaci server, potom Lambda. Obe dostanú rovnaký počet požiadaviek, rovnakú súbežnosť a rovnaký simulovaný čas ERP volania.

### 1. Klasický server

Obraz sa zostavuje z adresára `aws_invoice/`, aby bol v kontexte aj `src/invoice.py`:

```sh
docker build -f baseline/Dockerfile -t classic-invoice-server .
docker run --rm -p 8080:8080 classic-invoice-server
```

V druhom termináli spustite burst:

```sh
.venv/bin/python loadtest.py --target http \
  --requests 200 --concurrency 100 --simulate-io-ms 200
```

Očakávaný výsledok: priepustnosť sa zastaví približne na piatich požiadavkách za sekundu (jedno 200 ms volanie za druhým), histogram latencií má tvar rovnomerne stúpajúceho frontu a `unique instances` je **1**. Pri predvolenom časovom limite desať sekúnd časť požiadaviek skončí ako `timeout` — to je presne ten moment, keď by zákazník videl chybu.

Server nie je zámerne spomalený. Je to jeden proces, ktorý spracúva jednu požiadavku naraz, teda presne to, ako sa malá služba zvyčajne nasadí ako prvá. Viac workerov by strop posunulo, ale nezrušilo; stále platí veľkosť zvoleného stroja.

### 2. Tá istá práca na Lambde

```sh
AWS_DEFAULT_REGION=eu-north-1 .venv/bin/python loadtest.py --target lambda \
  --requests 200 --concurrency 100 --simulate-io-ms 200
```

Očakávaný výsledok: žiadne timeouty, p99 pod sekundu a `unique instances` v desiatkach — každé prostredie obslúžilo jednu alebo dve požiadavky. Oba behy zapíšu CSV do `results/`, takže čísla sa dajú vložiť do prezentácie.

Nástroj používa boto3 klienta s poolom nastaveným podľa `--concurrency` a s **vypnutým opakovaním volaní**. Predvolený pool má desať spojení, takže bez tejto úpravy by sa burst zaradil do frontu už v klientovi a meranie by hovorilo o boto3, nie o Lambde. Vypnuté opakovanie zaručí, že zahltené volania zostanú v štatistike viditeľné namiesto toho, aby ich klient potichu zopakoval do úspechu.

### 3. Druhá strana: elasticita má strop

Serverless nie je neobmedzený. Dočasne obmedzte súbežnosť funkcie a burst zopakujte:

```sh
aws lambda put-function-concurrency \
  --function-name invoice-pdf-generator --region eu-north-1 \
  --reserved-concurrent-executions 10

AWS_DEFAULT_REGION=eu-north-1 .venv/bin/python loadtest.py --target lambda \
  --requests 200 --concurrency 100 --simulate-io-ms 200 --label lambda-throttled
```

V zhrnutí pribudne nenulový riadok `throttled` a v CloudWatch vyskočí metrika `Throttles`. Limit potom zrušte:

```sh
aws lambda delete-function-concurrency \
  --function-name invoice-pdf-generator --region eu-north-1
```

K tomu patrí aj obmedzenie, ktoré toto demo zámerne nemá: skutočná fakturačná služba by zapisovala do databázy a sto súbežných funkcií znamená sto pokusov o spojenie. Preto sa v praxi používa RDS Proxy alebo DynamoDB.

### Jednoduché hromadné volanie

Ak chcete iba vygenerovať viac PDF súborov bez merania, poslúži pôvodný klient:

```sh
AWS_DEFAULT_REGION=eu-north-1 .venv/bin/python main.py --count 10 --parallel 5
```

Každé volanie dostane jedinečné ID a vlastný súbor v `output/`. `--parallel 5` je limit klienta; nameraná `ConcurrentExecutions` môže byť nižšia, keď sa krátke volania stihnú dokončiť pred ďalšími.

## CloudWatch

V konzole AWS otvorte **CloudWatch → Logs → Log groups → `/aws/lambda/invoice-pdf-generator`**. Skontrolujte **Retention: 7 days** a udalosti s `request_id`, `invoice_id`, `item_count`, `outcome`, `instance_id` a `cold_start`. Pri neplatnom vstupe má byť `outcome=invalid_invoice`.

Pri studenom štarte vypíše runtime navyše riadok `REPORT` s poľom **`Init Duration`**. To je smerodajná cena vytvorenia prostredia; `init_ms` z našej telemetrie je iba jej časť, ktorú vie zmerať aplikačný kód. Studené štarty posledného burstu nájdete týmto dotazom v **Logs Insights**:

```
fields @timestamp, @initDuration, @duration
| filter ispresent(@initDuration)
| sort @timestamp desc
| limit 20
```

Potom otvorte **CloudWatch → Dashboards → `invoice-pdf-demo-invoice-pdf`**. Widgety čítajú metriky funkcie v regióne, v ktorom je stack nasadený (samotný dashboard je globálny). Sledujte tieto hodnoty pred spustením a po spustení dema:

| Metrika | Čo ukazuje |
|---|---|
| `Invocations` | Počet volaní vrátane validačnej chyby. |
| `Duration` | Priemer aj maximum. Maximum odhalí studené štarty, priemer ich v burste schová. |
| `ConcurrentExecutions` | Najvyšší počet súčasne bežiacich vykonaní v intervale. Pri deme B je to krivka od nuly k desiatkam a späť na nulu. |
| `Errors` | Nespracované chyby funkcie; pri bežnom deme sa očakáva nula. |
| `Throttles` | Odmietnuté volania pre limity súbežnosti. Nula, kým zámerne neobmedzíte súbežnosť podľa kroku 3 dema B. |

Lambda odosiela metriky do CloudWatch v **jednominútových intervaloch**. Po burste počkajte na ďalší dátový bod a obnovte dashboard; nula sa v niektorých grafoch môže zobraziť ako chýbajúci bod. [Metriky Lambda v CloudWatch](https://docs.aws.amazon.com/lambda/latest/dg/monitoring-metrics.html), [logy Lambda](https://docs.aws.amazon.com/lambda/latest/dg/monitoring-cloudwatchlogs.html)

## Náklady

Ukážka beží na bezplatnej úrovni AWS pre nové účty a mimo nej stojí centy za jedno predvedenie. Funkcia má 512 MB / 15 s, mimo burstu je súbežnosť nula.

Presné sadzby sa menia podľa regiónu — skontrolujte oficiálne cenníky pred nasadením:

- **Lambda** — účtovaná za počet volaní a GB-sekundy; 200 volaní v deme B je rádovo centy.
- **CloudWatch Logs** — účtovaný ingest a úložisko; log group má retenciu 7 dní a odstráni sa pri `sam delete`.
- **CloudWatch Dashboard** — účtovaný mesačne, kým existuje stack.
- **S3 artefakty SAM** — SAM bucket sa `sam delete` bez `--s3-bucket` neodstráni — skontrolujte ručne.

Ceny overte v [AWS Lambda pricing](https://aws.amazon.com/lambda/pricing/) a [CloudWatch pricing](https://aws.amazon.com/cloudwatch/pricing/) pre región `eu-north-1`. Nasadzujte iba do vlastného účtu a po deme spustite `sam delete`. V repozitári nie sú reálne fakturačné údaje — PDF obsahuje iba fiktívnu ukážku s celkovou sumou EUR 133.71.

## Upratanie po prezentácii

Z adresára `aws_invoice/` odstráňte iba stack tejto ukážky:

```sh
sam delete --stack-name invoice-pdf-demo --region eu-north-1
```

SAM sa spýta na potvrdenie odstránenia stacku a jeho nasadzovacích artefaktov. Tento príkaz neodstráni S3 bucket SAM, pokiaľ nezadáte `--s3-bucket`. Spravovaný alebo zdieľaný bucket môžu používať aj iné stacky; neodstraňujte ho bez overenia. Samostatný bucket určený iba pre toto demo odstráňte až po potvrdení, že ho nič iné nepoužíva. [Príkaz `sam delete`](https://docs.aws.amazon.com/serverless-application-model/latest/developerguide/sam-cli-command-reference-sam-delete.html)

Existujúca Lambda `string-reversal` nie je súčasťou tohto stacku. Na kontrolu jej stavu pred ukážkou a po uprataní môžete použiť AWS CLI:

```sh
aws lambda get-function-configuration \
  --function-name string-reversal \
  --region eu-north-1 \
  --query '{Arn:FunctionArn,CodeSha256:CodeSha256,LastModified:LastModified}'
```

Koreňový `main.py` zostáva samostatným smoke testom funkcie `string-reversal`.
