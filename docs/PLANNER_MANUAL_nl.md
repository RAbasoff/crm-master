# Handleiding Werkplanning (Planner) — ProMaster CRM

**Bestemd voor:** de planner (Lukas) die de productie in Moeskroen plant, klantorders beheert, Excel-planningen (EOY / LISA) importeert, de machinebelasting bewaakt en de werkvloer aanstuurt.

> **Bijgewerkte editie — versie 2.20.15.01 (2026-12-27):** volledig herzien voor het vernieuwde dashboard voor de planner, het vereenvoudigde menu (5 onderdelen), de eerlijke berekening van machinebelasting per afdeling met snelle invoer per cel, de snelkeuze van productielijnen en de automatische Excel-import van zowel matrix-kalenders als LISA-productie-exports.

---

## 1. Overzicht en wat er verbeterd is

De module **Werkplanning** brengt klantorders, productie per dag, machinebelasting, storingen/onderhoud (OH) en de werkvloer samen in één overzicht.

**Belangrijkste verbeteringen in deze versie:**
1. **Eigen startscherm op het hoofdscherm (`/`) voor de planner:** bij het inloggen ziet u direct de productie van vandaag en morgen, de machinebezetting per afdeling, welke machines defect of in onderhoud zijn, en de verwachte leveringen van de komende 7 dagen.
2. **Overzichtelijk menu met 5 hoofdonderdelen:**
   - **📅 Weekplanning** (`/planning`)
   - **🔥 Machinebelasting** (`/planning/load`)
   - **📋 Klantorders** (`/planning/orders`)
   - **🏭 Werkvloer** (`/planning/floor`)
   - **📊 Rapports** (`/planning/plan-vs-fact`)
3. **Eerlijke machinebelasting:** werkdagen ma–vr (weekends standaard op 0 u, optioneel aan te vinken), echte rekening met de status van de machine (`Defect`, `OH`, `Offline`), geen eindeloze rode kleuring meer door oude of gepauzeerde storingen, en groepering per afdeling.
4. **Snel inplannen met één klik:** klik op **`+`** in een vrije cel op de machinebelasting om direct een opdracht aan te maken, of gebruik de snelkeuze-knoppen voor productielijnen op de pagina **Productie**.
5. **Slimme Excel-import:** herkent automatisch zowel **matrix-kalenders** (zoals `EOY PLANNING LUKASZ.xlsx`) als **LISA-productie-exports met `Werkorder`** (zonder verplicht ordernummer).

---

## 2. Uw startscherm (Dashboard `/`) en het menu

Na het inloggen komt u direct op uw persoonlijke planner-dashboard (**`/`**). Bovenaan staan 4 kerncijfers:
- **PRODUCTIE VANDAAG** — aantal afgeronde en lopende taken vandaag, plus waarschuwing bij achterstallige taken.
- **GEPLAND MORGEN** — wat er morgen op de planning staat.
- **MACHINES VANDAAG** — hoeveel productiemachines vrij, bezet of niet beschikbaar zijn.
- **OPEN KLANTORDERS** — openstaande orders en leveringen binnen 7 dagen.

Daaronder vindt u:
- **Snelknoppen:** Weekplanning, Machinebelasting, Nieuwe productie, Klantorders, Excel importeren en Werkvloer.
- **Productie vandaag & morgen:** met directe knoppen **▶ Start** en **✅ Gereed**.
- **Snel plannen per lijn / machine:** directe snelkoppelingen naar de belangrijkste lijnen (CAVECO 1–5, ProSeal, Oktopus 3–4, Vulbus 1–2, Seydelman).
- **Machinebezetting vandaag per afdeling** en **Niet beschikbaar vandaag** (alle actieve defecten en OH).
- **Verwachte leveringen (komende 7 dagen).**

---

## 3. Eenmalige instellingen (door beheerder / hoofd TD)

Om foutloze uren en een overzichtelijke machinekeuze te garanderen, stelt de beheerder eenmalig drie zaken in bij **Machines** (`/machines`):

1. **Meenemen in planning (vinkje op de machinekaart):**
   - Alleen productiemachines (50 actieve productielijnen en toestellen) staan standaard in de planner.
   - Niet-productieapparatuur (zoals `Test Machine`, `Lift Gunter`, `Draaitafel`, `Metaaldetector`, `Snelport`, `Vriestoennel`, `STEEN` en buiten-gebruik gestelde ovens) staat uitgevinkt in de planner, maar blijft gewoon zichtbaar in het machineregister.
2. **Dagcapaciteit (planning):**
   - Standaard volgt een machine de gekozen dagcapaciteit (8, 10, 12, 14 of 16 uur = 2 shifts).
   - Heeft een eigen lijn een andere capaciteit (bijv. 8 u of 12 u per dag), dan vult de beheerder dat in bij **Dagcapaciteit (planning)** op de machinekaart.
3. **Planning rate (`Plan snelheid`):**
   - Vul de norm in **kg/uur** in voor verwerking (Seydelman 6000 kg/u, Ghunter Trommel 150 kg/u, Rhule menger 160 kg/u, TREIF Argon 3500 kg/u, Vulbus 2 8700 kg/u) of **st/uur** voor verpakking en etikettering (CAVECO 1: 600 st/u, CAVECO 2–5: 1020 st/u, ProSeal: 1200 st/u, Oktopus MAX: 3900 st/u).
   - Het programma controleert nu automatisch of de eenheid van uw opdracht (`kg` of `st`) overeenkomt met de eenheid van de machinenorm.

---

## 4. Machinebelasting (`/planning/load`) — kern van de planning

Op **🔥 Machinebelasting** ziet u de hele week in één oogopslag, gegroepeerd per afdeling van Moeskroen:
- 🥩 **Werkvoorbereiding**
- 🔥 **Warme bereiding**
- ❄️ **Koude bereiding**
- 📦 **Warm inpak & verpakking**
- 🏷️ **Logistiek & etikettering**

### Hoe de belasting wordt berekend
- **Werkdagen:** standaard **maandag t/m vrijdag**. Zaterdag en zondag staan op `—` (0 u capaciteit), tenzij u **Weekends meetellen** aanvinkt. Zo ziet u meteen als er in het weekend wordt gepland hoeveel overuren dat zijn.
- **Dagcapaciteit:** kies bovenaan `8u`, `10u`, `12u`, `14u` of `16u`.
- **Echte beschikbaarheid:**
  - Staat een machine op **Defect** of **Onderhoud (OH)** (zoals `Oktopus MAX [1]` defect of `Oktopus MAX [2]` in onderhoud), dan is de beschikbare capaciteit `0u`.
  - Een actieve open storing blokkeert alleen de storingdag en vandaag (tot hersteldatum indien bekend); **gepauzeerde** storingen (`paused`) geven een waarschuwing maar blokkeren niet onnodig alle toekomstige weken.
  - Geplande **OH** (`Onderhoudskalender`) trekt de geplande uren automatisch af (8 u per dag, of 0 u bij meerdere OH-taken op één dag).
- **Shiftoverzicht:** staan taken ingedeeld in Shift 1 of Shift 2, dan ziet u dit direct in de cel (`S1: 4u`, `S2: 6u`).

### Filters en weergave
- **Afdeling:** filter op één werkplaats of toon `Alle`.
- **Alleen bezet / storingen:** verbergt volledig lege machines voor een snel dagoverzicht.
- **Alle machines:** toont desgewenst ook de niet-productiemachines (66).
- **🔒 Strikte modus:** zet u dit aan, dan weigert het systeem om een taak op een defecte/OH-dag op te slaan (tenzij u expliciet *Forceren* aanvinkt).

### Direct inplannen via een cel (de `+` knop)
1. Klik in de gewenste cel op **`+`**. Het venster **Snel inplannen op machine** opent met de machine en datum al ingevuld.
2. Vul **Product** in (bijv. `LIDL Roulade Kalkoen Kastanje 500g`).
3. Vul **Aantal** en **Eenheid** in (bijv. `12000` en `kg`).
4. De **Uren** worden automatisch berekend op basis van de machinenorm (bijv. `12000 ÷ 6000 = 2u`). Wijkt de eenheid af van de norm, dan verschijnt een gele waarschuwing.
5. Kies optioneel **Shift** (`Shift 1 (08–16)` of `Shift 2 (16–24)`) en klik op **Opslaan**.

### Verplaatsen via slepen (Drag & Drop)
Sleep een gepland blok eenvoudig naar een andere dag of een andere machine om te herplannen.

---

## 5. Productieplanning en snelkeuze van lijnen (`/planning/production`)

Op **Productie** voert u losse productie-opdrachten in of bewerkt u bestaande regels:
1. Gebruik **⚡ Snelkeuze lijn** (CAVECO 1–5, ProSeal, Oktopus 3–4, Vulbus 1–2, Seydelman, Gunter 1–2, TREIF Argon/+, Ishida, MHS Slicer, CRETEL, Boldt) met één klik om machine en eenheid in te stellen.
2. Kies de machine uit de lijst (gegroepeerd per afdeling, met `[Defect]` / `[OH]` melding en snelheid erachter).
3. Vul product, aantal, datum en eventueel shift/werkorder/lot in.
4. **Controle op ontbrekende uren:** slaat u een machine-opdracht op met `0` uur, dan waarschuwt het systeem dat de opdracht als `0u` in de belasting zou tellen.
5. Onder het formulier ziet u direct de **live machinebelasting** voor de gekozen dag met gratis vensters deze week.
6. Via de selectievinkjes in de tabel kunt u meerdere taken tegelijk op **Gereed** zetten of in bulk verplaatsen (`↔ Move selected`).

---

## 6. Slimme Excel-import (`/planning/orders/import`)

Klik op **📥 Excel** in de menubalk of **Excel importeren** op uw dashboard. Het systeem herkent **drie soorten bestanden automatisch** (`.xlsx`, `.xlsm`, `.csv`):

1. **Matrix-kalender (zoals `EOY PLANNING LUKASZ.xlsx`):**
   - Herkent automatisch bestanden waarbij **rijen = artikelen** en **kolommen = datums** zijn.
   - Toont direct hoeveel dagen, artikelen en nieuwe productie-regels zijn gevonden.
   - Kies de eenheid (`st` of `kg`) en optioneel een standaardmachine en klik op **Importeren in productieplanning**.
   - **Dubbel importeren is veilig:** regels die al op die datum bestaan worden herkend als `al gepland` en overgeslagen.
2. **LISA-productie-export (zoals `TEST PLANNING 2026 - 30 November.xlsx`):**
   - Herkent automatisch `Werkorder`, `Artikel`, `Omschrijving`, `Aant.P`, `Eh`, `Einddat.` en `Lot`.
   - Heeft geen apart klantordernummer nodig: elke regel wordt gekoppeld aan zijn werkorder (`WO-26163817`).
3. **Klantorders uit LISA / Excel / CSV:**
   - Maakt klantorders (`KO-JJJJMMDD-NNNN`) met orderregels aan. In de orderkaart verdeelt u de hoeveelheid over verpakkingstypes (`Plastic`, `Aluminium`) en maakt u productiestappen aan met automatische deadline-controle tegen de leverdatum.

---

## 7. Werkvloer (`/planning/floor`)

Op **🏭 Werkvloer** ziet de operator op telefoon of tablet wat er vandaag en de komende dagen moet gebeuren:
- Grote knoppen **▶ Start** en **✅ Gereed**.
- Druk op **▶ Start** op een volgende stap (bijv. `Verpakken`) — de vorige stap van dezelfde orderregel wordt automatisch op `Gereed` gezet.
- De planner ziet op hetzelfde scherm en op zijn dashboard direct wat er in productie is en wat al afgerond is.

---

## 8. Rapporten, KPI en Prognose (`/planning/plan-vs-fact`, `/planning/kpi`, `/planning/load/forecast`)

- **KPI (`/planning/kpi`):** toont in één oogopslag inkoop, productie, verzending en de **totale machinebezetting van alle productiemachines** deze maand, plus een tabel **Machinebezetting deze maand** per machine en daggrafiek. Als er nog geen uren op machines zijn ingevuld, krijgt u een duidelijke melding in plaats van lege nullen.
- **Prognose (`/planning/load/forecast`):** toont 4 of 8 weken vooruit per machine, met eerlijke overbelasting en **Beste vrije vensters** (alleen op werkdagen ma–vr).
- **Plan vs Werkelijk (`/planning/plan-vs-fact`):** vergelijkt geplande kg/st met werkelijke output, branche, afschrijvingen en uren, met export naar **Excel** en **PDF**.

---

## 9. Planning-magazijn (`/warehouse/planner-voorraad`)

Het fabrieksmagazijn van de planner (`Magazijn CM` / `Inkomende frigo`) staat strikt los van het technisch magazijn van de technische dienst (`Magazijn Techniek (MT)`). Zo raken grondstoffen en verpakkingen nooit vermengd met technische onderdelen.

---

## 10. Veelvoorkomende vragen en oplossingen

- **Waarom staat er `— u` (geen uren) bij een taak?** Bij het aanmaken waren geen uren ingevuld en had de machine geen `Plan snelheid` ingevuld. Vul de norm in op de machinekaart of pas de uren aan via Productie.
- **Waarom staat een machine op `0u` capaciteit?** De machine heeft status `broken` (Defect), `maintenance` (OH) of `offline`, of er staat een actieve storing/OH op die dag. Bekijk de reden links in de rij op `Machinebelasting` of in het dashboard.
- **Kan ik toch plannen op een dag met storing/OH?** Ja — in de snel-modal of productieformulier kunt u **Forceren / Toestaan bij storing** aanvinken. Staat **Strikte modus** aan, dan moet dat bewust met dat vinkje.
- **Wat ziet de planner NIET?** Strikte rol-scheiding: de planner ziet geen wachtwoorden, geen technische onderhoudsplannen, geen facturen en niet het MT-magazijn.
