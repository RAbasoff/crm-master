# Handleiding planner. Module «Planning»

**Voor wie:** degene die klantorders aanneemt, de vleesinkoop plant, over de

> **Updated for version 2.20.1.05** — see sections 13–15 at the end of the file (Excel import, shop floor screen, role permissions).
verwerking verdeelt en de verzending bewaakt.
**Wat erin staat:** waar u klikt, wat u waar invult, wat de cijfers op het
scherm betekenen, waar u het eerste naar kijkt en welke fouten het vaakst
voorkomen.

In het programma staat alles in het Nederlands. In deze handleiding staat bij
elk punt hoe het **op het scherm** heet — zoek precies op die woorden.

---

## 1. Waarom deze module

Drie dingen leefden vroeger los van elkaar:
- de inkoop van vlees (hoeveel en wanneer het komt),
- de verdeling over de machines (wat op welke machine gebeurt),
- de verzending naar klanten (wat en wanneer wegrijdt).

De Planner houdt dit in **één keten**:

```
Klantorder
   └─ Regel (product, aantal, verzenddatum)
        ├─ Inkoop grondstof
        ├─ Verwerking op de machine        ← machine-uren
        ├─ Handmatig portioneren (parallel)← manuren
        ├─ Verpakken op de machine         ← machine-uren
        ├─ Etiketteren op de machine       ← machine-uren
        └─ Verzending
```

Het voordeel: u ziet welke machine belast is, hoe zwaar en hoe lang. Onderhoud
(OH) plan je dus in vrije uren, en niet midden in de productie.

---

## 2. Waar staat het in het programma

In het linkermenu:

| Menu-item | Wat het is | Adres in de browser |
|---|---|---|
| **📋 Customer orders** | Klantorders — HET HOOFDSCHERM | `/planning/orders` |
| **📊 Planning** | Weekkalender | `/planning` |
| 🛒 Purchases | Inkoop grondstof (algemene lijst) | `/planning/purchases` |
| ⚙️ Production | Productie (algemene lijst van alle stappen) | `/planning/production` |
| 🚚 Shipments | Verzendingen (algemene lijst) | `/planning/shipments` |
| 📊 Machine load | **Machinelast** | `/planning/load` |
| 📈 Forecast | Belasting 1–12 weken vooruit | `/planning/load/forecast` |
| 📉 KPI | Cijfers per maand | `/planning/kpi` |

**De werkplek van de planner** is `/planning/orders` (orders) en
`/planning/load` (machinelast). De rest zijn hulplijsten.

---

## 3. Wat u EEN KEIZ moet laten instellen (vraag de beheerder)

Voor u gaat plannen vult de beheerder twee referentietabellen in.

### 3.1. Verpakkingstypes (Packaging types)

Waar: in de orderkaart, blok «📦 Packaging types».

Waarom: het handmatig portioneren gaat in **meerdere verpakkingstypes**. Eén
partij worst van 500 kg kan uiteenvallen in: 300 kg in plastic + 200 kg in
aluminium. Elk type gaat daarna over een eigen verpakkings- en
etiketteringslijn.

Standaard staan er twee types in:

| Code | Naam |
|---|---|
| `plastic` | Plastic |
| `aluminium` | Aluminium |

Komt er een nieuw type (vacuüm, folie, bakje) — vraag de beheerder om het aan
de lijst toe te voegen.

### 3.2. Machinesnelheid (Planning rate, kg/u)

Waar: **Machines** → machine openen → **«Edit»** → veld
**«Planning rate (kg/h)»**.

Waarom: zodat de **uren vanzelf berekend worden**.

```
stapuren = aantal / machinesnelheid
```

Bijvoorbeeld: VEMAG HP30E doet 120 kg/u. Order 500 kg → 500 / 120 = **4,2 u**.

Is de norm niet ingevuld — dan moet u de uren met de hand invullen (veld
«Hours»). **Vul de normen van alle machines in — dat haalt de grootste
foutenbron weg.**

---

## 4. Volledige werkcycli: van order tot verzending

### Stap 1. Klantorder aanmaken

1. Menu **📋 Customer orders** → bovenaan blok **«➕ New customer order»**.
2. Invullen:
   - **Client** (Klant) — verplicht;
   - **Contact** — met wie u gesproken hebt;
   - **Notes** — wat u moet onthouden.
3. **«Create»** klikken.

Het ordernummer wordt **automatisch** toegekend: `KO-JJJJMMDD-NNNN`
(bijv. `KO-20261128-0001`). U typt het niet zelf.

U komt in de orderkaart. Alles wat volgt gebeurt daar.

### Stap 2. Orderregels toevoegen

Een order = kop + regels. Er mogen **zoveel regels** zijn als u wilt (1..N)
en het aantal per regel mag **elke omvang** hebben (van 12 kg tot 500 kg).

In de orderkaart → blok **«➕ New line»**:

| Veld op het scherm | Wat u invult | Verplicht? |
|---|---|---|
| **Code** | Artikelcode (als die er is) | nee |
| **Product** | Naam van het product | **ja** |
| **Kind** | Soort (bijv. «doktersworst», «jachtworst») | nee |
| **Type** | Type (bijv. «worst», «gehakt») | nee |
| **Qty** | Aantal | ja (bij voorkeur invullen) |
| **Unit** | Eenheid (standaard `kg`) | ja |
| **Shipment date** | **Verzenddatum naar de klant** | **ja** |
| **Fulfilment** | `Produce` (maken) of `From stock` (uit voorraad) | ja |
| **Work order** | Werkordernummer uit LISA | nee |
| **Lot** | Partijnummer | nee |

**Belangrijk bij `Fulfilment`:**
- **Produce** — de regel wordt geproduceerd. Er komen stappen bij (stap 4–5).
- **From stock** — we leveren **uit voorraad**, er wordt niets gemaakt.
  Er komen GEEN stappen. Gebruik dit als het product al in de koelcel
  (LaadKade) ligt.

**«Add»** klikken.

### Stap 3. De regel per verpakkingstype splitsen

Onder de regel staat het blok **«📦 Packaging types»**.

Hier geeft u aan hoeveel van **welk** verpakkingstype:
- 300 kg → Plastic
- 200 kg → Aluminium

Per type: kiezen in de lijst, aantal invullen, **➕** klikken.

**Waarom:** daarna gaat elk type over een eigen verpakking en eigen
etikettering. Heeft de regel maar één verpakking — voeg dan één regel toe.

### Stap 4. Inkoop grondstof

Blok **«🛒 Raw material purchase»**.

| Veld | Wat u invult |
|---|---|
| **Qty** / **Unit** | Hoeveel vlees er ingekocht wordt |
| **Supplier** | Leverancier (uit de lijst) |
| **Date** (Planned date) | Wanneer de grondstof binnenkomt |

**➕** klikken.

**Waar u op let:** de aankomstdatum moet **vóór** de verwerkingsdatum liggen.
U kunt geen verwerking op 01.12 plannen als het vlees op 03.12 komt.

### Stap 5. Productiestappen (het belangrijkste)

Blok **«⚙️ Production stages»**. Voor één regel maakt u **meerdere
stapregels** — één per handeling.

#### De vier staptypes

| Op het scherm | Wat het is | Machine? | Uren tellen mee in de last? |
|---|---|---|---|
| **Verwerking** (process) | Verwerking op de machine (VEMAG, CAVECO, Ishida…) | **ja** | **ja** |
| **Handmatig portioneren** (pack_manual) | Handmatig portioneren aan de conveyor | **nee** | **nee** |
| **Verpakken** (pack) | Verpakken op de machine (CAVECO / ProSeal) | **ja** | **ja** |
| **Etiketteren** (label) | Etiketteren (Oktopus MAX 1–4) | **ja** | **ja** |

#### Hoe u het invult

| Veld | Waar u op let |
|---|---|
| **Stage** | Staptype kiezen (zie tabel hierboven) |
| **Packaging** | Verpakkingstype (verplicht bij `pack_manual`, `pack`, `label`) |
| **Machine** | Machine. **Bij `Handmatig portioneren` verborgen** — daar is geen machine |
| **Qty** | Hoeveel kg door deze stap gaat |
| **Hours** | Uren. **Worden automatisch berekend** = Qty / machinesnelheid. Met de hand bij te stellen |
| **People** | Alleen bij `Handmatig portioneren` — hoeveel mensen aan de conveyor |
| **Person-hours** | Alleen bij `Handmatig portioneren` — manuren |
| **Date** | Uitvoeringsdatum |
| **Shift** | Ploeg: 1 of 2 |

**➕** klikken.

#### De hoofdregel over het handmatig portioneren

> **Het handmatig portioneren loopt PARALLEL met de verwerking** — de mensen
> staan aan de conveyor terwijl dezelfde worst gemaakt wordt. De uren daarvan
> zijn dus **dezelfde uren als van de machine**.

Wat daaruit volgt:
1. Bij de stap `Handmatig portioneren` is er **geen machine** en **geen
   machine-uren**.
2. Die uren tellen **NIET mee in de machinelast** (anders wordt dubbel geteld).
3. In plaats van machine-uren houden we het **aantal mensen** en de
   **manuren** bij.
4. Datum en ploeg zijn **dezelfde** als bij de verwerking.

In de lijst staat zo'n regel geel gemarkeerd met
«parallel — not counted in machine load».

#### Voorbeeld: regel 500 kg worst, verzending 04.12

| Stap | Verpakking | Machine / mensen | Datum | Wat u invult |
|---|---|---|---|---|
| Verwerking | — | VEMAG HP30E | 01.12, ploeg 1 | Qty 500, Hours 4,2 (auto) |
| Handmatig portioneren | Plastic | 3 personen | 01.12, ploeg 1 | Qty 300, People 3, Person-hours 24 |
| Handmatig portioneren | Aluminium | 2 personen | 01.12, ploeg 1 | Qty 200, People 2, Person-hours 16 |
| Verpakken | Plastic | CAVECO-2 | 02.12, ploeg 2 | Qty 300, Hours 3 (auto) |
| Verpakken | Aluminium | ProSeal | 02.12, ploeg 2 | Qty 200, Hours 2 (auto) |
| Etiketteren | Plastic | Oktopus MAX [1] | 03.12, ploeg 1 | Qty 300, Hours 1 |
| Etiketteren | Aluminium | Oktopus MAX [2] | 03.12, ploeg 1 | Qty 200, Hours 1 |

### Stap 6. Verzending

Blok **«🚚 Shipment»**.

| Veld | Wat u invult |
|---|---|
| **Qty** | Hoeveel er weggaat (staat al uit de regel) |
| **Packaging** | Verpakkingstype |
| **Transport** | Transport / vervoerder |
| **Date** | Verzenddatum (staat al uit de regel) |

**➕** klikken.

### Stap 7. Feit en breuk (als het werk klaar is)

Als een stap klaar is, noteert u in de algemene lijst **⚙️ Production** (of in
de kaart) het feit:
- hoeveel er **in** ging (input),
- hoeveel er **uit** kwam (output),
- hoeveel **breuk** (defect) en **waarom** (defect reason),
- hoeveel er **afgeschreven** is (write-off) en **teruggekomen** (return).

In de orderkaart ziet u per regel:
**Plan · Done · Defect · Write-off · Return · Yield %** (uitval).

**Yield % = uit / in × 100.** Daalt de uitval — dan is dat reden om de machine
te controleren (breuk van één machine = reden om hem op onderhoud te zetten).

---

## 5. Machinelast — hoe u het leest

Menu **📊 Machine load** (`/planning/load`).

Dit is een raster: **rijen = machines**, **kolommen = dagen van de week**.

### Wat staat er in een cel

```
50%                ← percentage belasting
Worst 500kg 4.2h   ← wat er gepland staat
Σ 4.2h             ← totaal uren die dag
−8h                ← hoeveel uren onbeschikbaar (storing/OH)
```

### Het percentage

```
% = bezet / (16 u − onbeschikbaar)
```

- **16 u** — capaciteit van de machine per dag (2 ploegen × 8 uur).
- **Onbeschikbaar (−8h)** — een dag waarop de machine stilviel: storing (🔧),
  OH (🔩), onderhoud aan andere apparatuur (🛠). Zo'n dag haalt één ploeg weg.

### Kleur van de cel

| Kleur | Betekenis |
|---|---|
| leeg / grijs | niets gepland |
| groen | tot 50 % |
| geel | 50–80 % |
| oranje | 80–100 % |
| rode achtergrond | **conflict** — er staat plan én die dag storing/OH |

### Markeringen (icoontjes)

| Icoon | Wat het betekent |
|---|---|
| 🔧 | Storing (melding) |
| 🔩 | OH / onderhoudsplan |
| 🛠 | Onderhoud aan andere apparatuur (MRO) |
| 🔴 | Overbelasting (>16 u op één dag) |
| ⚠️ | Dubbel werkordernummer |

### Prognose (Forecast)

Menu **📈 Forecast** — warmtekaart voor 1–12 weken vooruit. In de cel staat het
**percentage**, in de tooltip (muis erop) de uren: bezet / beschikbaar, vrij,
overbelasting.

### KPI

Menu **📈 KPI** — per maand: benutting van de machines (geplande uren /
capaciteit), top-machines in uren, verdeling per dag.

---

## 6. Belasting verplaatsen (als een machine stilstaat)

Dit is de belangrijkste handeling van de planner bij problemen.

### 6.1. Eén stap verplaatsen

1. In de orderkaart (of in de lijst Production) de betreffende stap zoeken.
2. Op de knop **«↔ Move»** klikken.
3. Er verschijnt een venster met de **vrije uren van alle machines op die
   datum**:
   ```
   VEMAG HP30E — 8 h free (current)     ← huidige machine
   VEMAG HP30E №2 — 16 h free
   CAVECO-2 — 16 h free
   ...
   ```
4. Een **nieuwe machine** kiezen, eventueel een **nieuwe datum** en **ploeg**.
5. In het veld **Reason** (Reden) opschrijven waarom u verplaatst:
   `storing`, `OH`, `overload`.
6. **«Move»** klikken.

Wat er gebeurt:
- de uren gaan van de oude machine en dag af;
- de uren komen op de nieuwe machine en dag;
- er komt een regel in het logboek (wie, wat, wanneer, waarom);
- er komt een melding over de verplaatsing.

### 6.2. Meerdere stappen tegelijk verplaatsen

Menu **⚙️ Production**:
1. Vinkjes zetten bij de gewenste regels (of «Select all»).
2. In het blok **«↔ Move selected»** machine, datum, ploeg en reden kiezen.
3. **«Move»** klikken — alle geselecteerde stappen gaan in één keer mee.

---

## 7. Wat te doen bij een storing — stap voor stap

1. Er komt een melding (Storingen) → op de machinelast verschijnt bij die
   machine die dag een **🔧** en, als er plan staat, een **rode achtergrond**.
2. Open **📋 Customer orders** en zoek de orders met die machine
   (of open **⚙️ Production** en filter op machine).
3. Klik bij elke getroffen stap op **«↔ Move»**.
4. Kijk in het verplaats-venster naar **free hours** — kies een machine met
   genoeg uren.
5. Schrijf bij Reason `storing` — dan is later in het logboek te zien waarom
   het plan wijzigde.
6. Viel een hele afdeling stil — gebruik de **bulkverplaatsing** (punt 6.2).

---

## 8. Waar u op let (rode vlaggen)

| Wat u ziet | Wat het betekent | Wat u doet |
|---|---|---|
| **⚠️ Not enough free capacity before the shipment date** (gele melding in de orderkaart) | De order past niet in de capaciteit vóór de verzenddatum | Machine erbij, stappen eerder, of verzenddatum verplaatsen |
| **Shipment date is in the past** (rode melding) | De verzenddatum ligt al achter u | Order afsluiten (done/cancelled) of datum verplaatsen |
| Cel **rood** (🔧 + plan) | Er staat werk gepland, maar de machine is stuk | Stap verplaatsen (zie punt 6) |
| **🔴** (overload) | Meer dan 16 u op één dag | Spreiden over een andere dag of andere ploeg |
| **⚠️** (duplicate plan) | Hetzelfde werkordernummer staat er twee keer | Controleren — waarschijnlijk een dubbel |
| **Yield %** lager dan gebruikelijk | Veel breuk / verlies | Defect per stap bekijken; ligt het aan de machine — op onderhoud zetten |
| Inkoop met datum **ná** de verwerkingsdatum | De grondstof komt te laat | Verwerking verschuiven of inkoop versnellen |
| Regel `Handmatig portioneren` mét machine-uren | Dubbele telling | Mag niet: bij die stap hoort u geen machine-uren in te vullen |

---

## 9. Veelgemaakte fouten

1. **Verpakkingstype vergeten** bij de stappen `Verpakken` / `Etiketteren`.
   Zonder dat is niet te zien welke lijn wat doet.
2. **Uren met de hand ingevuld terwijl er een norm is.** Als de machine een
   snelheid (kg/u) heeft, worden de uren vanzelf berekend — vertrouw liever op
   de berekening en pas alleen in uitzonderingsgevallen aan.
3. **Handmatig portioneren op een aparte dag gezet.** Het hoort op **dezelfde
   dag en dezelfde ploeg** als de verwerking.
4. **Manuren als machine-uren geteld.** Nee: `People × uren` is arbeidsinzet,
   die telt niet mee in de machinelast.
5. **`Fulfilment = From stock` niet gekozen**, terwijl het product al op voorraad
   ligt. Het systeem wacht dan op productie die er niet komt.
6. **Machinesnelheden niet ingevuld.** Zonder dat zijn de uren gokwerk.
7. **Het feit niet bijgewerkt** (breuk/uitval). Dan kloppen KPI en Yield % niet.

---

## 10. Korte regels (voor aan de muur)

**Altijd:**
- Order = kop + regels. Het nummer komt vanzelf.
- Elke regel heeft een verzenddatum en verpakkingstypes.
- Handmatig portioneren = dezelfde dag en ploeg als de verwerking, en **zonder
  machine-uren**.
- Verpakken en etiketteren hebben elk hun eigen verpakkingstype.
- Vóór het plannen kijken we op de **machinelast**.
- Een stap verplaatsen gebeurt altijd met een reden (storing / OH / overload).

**Nooit:**
- Nooit de uren van het handmatig portioneren optellen bij de machinelast.
- Nooit verwerking plannen vóór de grondstof binnen is.
- Nooit een order zonder verzenddatum achterlaten.
- Nooit een rode cel op de machinelast negeren.

---

## 11. Woordenlijst: hoe de items op het scherm heten

| In het Russisch | Op het scherm (NL/EN) | Waar |
|---|---|---|
| Klantorder | Customer order | 📋 Customer orders |
| Orderregel | Line | orderkaart |
| Soort | Kind | regel |
| Type | Type | regel |
| Verpakkingstype | Packaging type | regel / stap |
| Inkoop grondstof | Raw material purchase | orderkaart |
| Verwerking | Verwerking (process) | stap |
| Handmatig portioneren | Handmatig portioneren (pack_manual) | stap |
| Verpakken | Verpakken (pack) | stap |
| Etiketteren | Etiketteren (label) | stap |
| Verzending | Shipment | orderkaart |
| Machine | Machine | overal |
| Uren | Hours | stap |
| Ploeg | Shift (1 / 2) | stap |
| Mensen | People | handmatig portioneren |
| Manuren | Person-hours | handmatig portioneren |
| Verplaatsen | ↔ Move | stap |
| Machinelast | Machine load | 📊 Machine load |
| Vrij | free | machinelast |
| Overbelasting | Overload 🔴 | machinelast |
| Storing | Breakdown 🔧 | machinelast |
| Onderhoud | Maintenance 🔩 | machinelast |
| Breuk | Defect | feit stap |
| Afschrijving | Write-off | feit stap |
| Retour | Return | feit stap |
| Uitval % | Yield % | orderkaart |
| Uit voorraad | From stock | regel (fulfilment) |
| Produceren | Produce | regel (fulfilment) |
| Reden | Reason | stap verplaatsen |

---

## 12. Controlelijst vóór u de order vrijgeeft

1. Heeft elke regel een **verzenddatum**?
2. Heeft elke regel **verpakkingstypes** en klopt de som met het aantal?
3. Heeft elke regel met `Produce` **alle stappen** (verwerking → portioneren →
   verpakken → etiketteren)?
4. Heeft het handmatig portioneren **geen machine** en **geen machine-uren**?
5. Staat de **inkoop** vóór de verwerking?
6. Zijn er op de **machinelast** geen rode cellen en geen 🔴 op de datums van
   deze order?
7. Staat er ergens «Not enough free capacity» — dan haalt de order het niet,
   nu oplossen.

Als u op alle zeven vragen «ja» kunt antwoorden — is de order goed gezet.

---

# ADDENDUM · version 2.20.1.05 (29-11-2026)

These sections were added after the manual was written. They cover two new
things: **importing orders from Excel** and the **shop floor screen** — plus
the permissions of the «Planner» role.

---

## 13. Option A: import orders from Excel (instead of typing)

If the orders come from **LISA** — do not type them. LISA can export Excel.

1. In LISA: export the customer orders to Excel (or CSV).
2. In ProMaster: **📋 Customer orders** → **📥 Import from Excel**.
3. Choose the file → **«Uploaden en analyseren»**.
4. A **preview** appears:
   - columns are detected automatically (`Ordernummer`, `Klant`, `Werkorder`,
     `Artikelcode`, `Omschrijving`, `Aantal`, `Eenheid`, `Leverdatum`, `Lot`);
   - if a column landed in the wrong place — correct it with the dropdown and
     press **«Opnieuw analyseren»**;
   - you see how many orders, how many lines, how many are **new**, how many
     were **already imported** (they will be skipped), plus errors and warnings;
   - line by line — what will be created.
5. **«Import bevestigen»** — the orders are written.

**What is imported:** only the skeleton — client, LISA order number, product,
quantity, **unit**, delivery date, work order number, lot.

**What is NOT imported:** machine allocation, stages, packaging split, hand
portioning, defects. That is your work.

**Important import rules:**

| Rule | Why |
|---|---|
| Importing the same file again **creates no duplicates** | orders are matched on the LISA number, lines on the line number |
| **The unit of measure comes from the file** | LISA has kg, pcs and pallets at the same time. It is never assumed to be kg |
| If the file has no unit — the line lands in the **warnings** | fill it in by hand on the line card |
| Belgian format is understood: `1.234,56`, dates `28-11-2026` / `2026-12-03` | no need to edit the file |
| The old `.xls` format cannot be read | save it as `.xlsx` |
| The import history is kept | you can see who uploaded what and when |

---

## 14. The shop floor screen «Werkvloer»: Start / Gereed

**Why.** The planner used to have no way of knowing that portioning on a
machine had finished and the product had moved on — that lived only in the
operator's head. Now it is recorded in the system.

**Where:** **🏭 Werkvloer** (`/planning/floor`) — built for phone/tablet.

The screen shows **the whole stage chain** per order line as large cards,
each with a big button:

```
⬜ Verwerking      VEMAG HP30E      01.12 · Dienst 1   [▶ Start]
⬜ Handmatig…      👥 3 mensen · 24 manuren            [▶ Start]
⬜ Verpakken       CAVECO-2         02.12 · Dienst 2   [▶ Start]
⬜ Etiketteren     Oktopus MAX [2]  03.12              [▶ Start]
```

**The most important rule:**

> **Press «Start» on a step — the previous steps of the same line close
> automatically.**
>
> If the next one has started, the previous one is physically finished: the
> product has moved to the next machine. You do not have to report it
> separately.

Example: the chain Verwerking → Handmatig portioneren → Verpakken →
Etiketteren. You press «Start» on `Verpakken` → `Verwerking` and
`Handmatig portioneren` turn into **Gereed** by themselves, and `Verpakken`
turns green with the status **«In behandeling»** (in progress).

**The three states of a step:**

| Icon | Status | Meaning |
|---|---|---|
| ⬜ | Gepland | planned, not started yet |
| ▶️ | In behandeling | **running right now** |
| ✅ | Gereed | finished |

**The buttons:**
- **▶ Start** — start the step (and close the previous ones);
- **✅ Gereed** — finish the step;
- **↩ Heropend** — put the step back into the plan if it was closed by mistake.

The same buttons are in the general list **⚙️ Production**, which also shows
the status **Bezig** (in progress).

**Filters on the shop floor screen:** by machine and by horizon
(1 / 2 / 3 / 7 / 14 days). Finished steps stay in the chain greyed out, so
you see the progress.

---

## 15. The permissions of the «Planner» role

The administrator gives the planner their login. A second planner is added
simply by creating a new user with the `planner` role — the permissions
follow automatically.

**What the planner sees and can do:**

| Section | Access |
|---|---|
| Customer orders (📋), shop floor (🏭), machine load (📊), production | full |
| Import from Excel | yes |
| Machines (⚙️) — list, card, **the kg/h rate** | view |
| Faults (⚠️ Storingen) | view |
| OH calendar and OH plans (📅) | view |
| Warehouse (📦) — finished goods stock | **view only** (to close a line from stock) |
| Notifications (🔔) and messages (✉️) | yes |
| **Settings, passwords, gas system, other devices** | **closed** |

**Where the planner gets their information:**

1. **Customer orders** — from LISA (Excel import) or from the management.
2. **What runs on which machine** — the planner allocates that (the stages).
3. **Machine speed (kg/h)** — machine card → the «Planning rate» field.
   The administrator fills it in. Hours are calculated from it automatically.
4. **What is broken** — the Storingen section (the red cell on the load map).
5. **When maintenance is due** — the OH calendar (the 🔧🔩 tags on the load map).
6. **What is already in stock** — so an order can be closed without production.

**What the planner does NOT do:** does not change settings, does not touch
passwords and users, does not manage the warehouse (only looks), and does
not deal with gas, electricity or water.
