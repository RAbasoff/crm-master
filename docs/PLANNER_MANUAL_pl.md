# Podręcznik planisty. Moduł «Planning»

**Dla kogo:** dla osoby, która przyjmuje zamówienia klientów, planuje zakup

> **Zaktualizowano dla wersji 2.20.1.05** — patrz sekcje 13–15 na końcu pliku (import z Excela, ekran hali, uprawnienia roli).
mięsa, rozdziela je na przetwórstwo i pilnuje wysyłek.
**Co jest w środku:** gdzie klikać, co gdzie wpisywać, co oznaczają liczby na
ekranie, na co patrzeć w pierwszej kolejności i jakie błędy zdarzają się
najczęściej.

W programie wszystko jest po niderlandzku. W tym podręczniku przy każdym
punkcie podano, jak dana rzecz nazywa się **na ekranie** — szukaj dokładnie
tych słów.

---

## 1. Po co ten moduł

Dawniej trzy rzeczy żyły osobno:
- zakup mięsa (ile i kiedy przyjedzie),
- rozdział na maszyny (co i na której maszynie robić),
- wysyłka do klientów (co i kiedy wyjeżdża).

Planista trzyma to w **jednym łańcuchu**:

```
Zamówienie klienta
   └─ Pozycja (produkt, ilość, data wysyłki)
        ├─ Zakup surowca
        ├─ Przetwórstwo na maszynie      ← godziny MASZYNY
        ├─ Ręczne porcjowanie (równolegle)← godziny LUDZI
        ├─ Pakowanie na maszynie          ← godziny MASZYNY
        ├─ Etykietowanie na maszynie      ← godziny MASZYNY
        └─ Wysyłka
```

Korzyść: widać, która maszyna jest obciążona, jak mocno i jak długo. Serwis
(OH) planuje się więc w wolne okna, a nie w samym środku rozruchu.

---

## 2. Gdzie to jest w programie

W menu po lewej:

| Pozycja menu | Co to jest | Adres w przeglądarce |
|---|---|---|
| **📋 Customer orders** | Zamówienia klientów — GŁÓWNY EKRAN | `/planning/orders` |
| **📊 Planning** | Kalendarz tygodniowy | `/planning` |
| 🛒 Purchases | Zakup surowca (lista ogólna) | `/planning/purchases` |
| ⚙️ Production | Produkcja (ogólna lista wszystkich etapów) | `/planning/production` |
| 🚚 Shipments | Wysyłki (lista ogólna) | `/planning/shipments` |
| 📊 Machine load | **Obciążenie maszyn** | `/planning/load` |
| 📈 Forecast | Obciążenie 1–12 tygodni naprzód | `/planning/load/forecast` |
| 📉 KPI | Wskaźniki miesięczne | `/planning/kpi` |

**Biurko planisty** to `/planning/orders` (zamówienia) i `/planning/load`
(obciążenie maszyn). Reszta to listy pomocnicze.

---

## 3. Co trzeba ustawić RAZ (poproś administratora)

Zanim zaczniesz planować, administrator wypełnia dwie tabele słownikowe.

### 3.1. Rodzaje opakowań (Packaging types)

Gdzie: w karcie zamówienia, blok «📦 Packaging types».

Po co: ręczne porcjowanie idzie w **kilka rodzajów opakowań**. Jedna partia
kiełbasy 500 kg może się rozłożyć tak: 300 kg w plastiku + 200 kg w
aluminium. Każdy rodzaj idzie potem własną linią pakowania i etykietowania.

Domyślnie są dwa rodzaje:

| Kod | Nazwa |
|---|---|
| `plastic` | Plastic (plastik) |
| `aluminium` | Aluminium |

Gdy pojawi się nowy rodzaj (próżnia, folia, tacka) — poproś administratora,
żeby dodał go do słownika.

### 3.2. Wydajność maszyny (Planning rate, kg/h)

Gdzie: **Machines** → otworzyć maszynę → **«Edit»** → pole
**«Planning rate (kg/h)»**.

Po co: żeby **godziny liczyły się same**.

```
godziny etapu = ilość / wydajność maszyny
```

Na przykład: VEMAG HP30E robi 120 kg/h. Zamówienie 500 kg → 500 / 120 =
**4,2 h**.

Jeśli normy nie ma — godziny trzeba wpisać ręcznie (pole «Hours»).
**Uzupełnij normy wszystkich maszyn — to usuwa główne źródło błędów.**

---

## 4. Pełny cykl pracy: od zamówienia do wysyłki

### Krok 1. Utworzyć zamówienie klienta

1. Menu **📋 Customer orders** → na górze blok **«➕ New customer order»**.
2. Wypełnić:
   - **Client** (Klient) — pole obowiązkowe;
   - **Contact** (Kontakt) — z kim rozmawiano;
   - **Notes** (Uwagi) — co warto zapamiętać.
3. Kliknąć **«Create»**.

Numer zamówienia nadaje się **sam**: `KO-RRRRMMDD-NNNN`
(np. `KO-20261128-0001`). Nie wpisujesz go ręcznie.

Trafiasz do karty zamówienia. Wszystko dalej dzieje się tam.

### Krok 2. Dodać pozycje zamówienia

Zamówienie = nagłówek + pozycje. Pozycji może być **dowolnie dużo** (1..N),
a objętość każdej — **dowolna** (choćby 12 kg, choćby 500 kg).

W karcie zamówienia → blok **«➕ New line»**:

| Pole na ekranie | Co wpisujesz | Obowiązkowe? |
|---|---|---|
| **Code** | Kod towaru (jeśli jest) | nie |
| **Product** | Nazwa produktu | **tak** |
| **Kind** | Rodzaj (np. «doktorska», «myśliwska») | nie |
| **Type** | Typ (np. «kiełbasa», «mielone») | nie |
| **Qty** | Ilość | tak (lepiej wypełnić) |
| **Unit** | Jednostka (domyślnie `kg`) | tak |
| **Shipment date** | **Data wysyłki do klienta** | **tak** |
| **Fulfilment** | `Produce` (zrobić) albo `From stock` (ze stanu) | tak |
| **Work order** | Numer werkorder z LISA | nie |
| **Lot** | Numer partii | nie |

**Ważne o `Fulfilment`:**
- **Produce** — pozycja jest produkowana. Powstają etapy (krok 4–5).
- **From stock** — wydajemy **ze stanu**, nic nie produkujemy.
  Etapy NIE powstają. Użyj tego, gdy produkt już leży w chłodni
  (LaadKade).

Kliknąć **«Add»**.

### Krok 3. Podzielić pozycję na rodzaje opakowań

Pod linią pozycji jest blok **«📦 Packaging types»**.

Tu podajesz, ile **jakiego** opakowania:
- 300 kg → Plastic
- 200 kg → Aluminium

Dla każdego: wybrać z listy, wpisać ilość, kliknąć **➕**.

**Po co:** dalej każdy rodzaj ma własny proces pakowania i etykietowania.
Jeśli pozycja idzie w jednym opakowaniu — dodaj jedną linię.

### Krok 4. Zakup surowca

Blok **«🛒 Raw material purchase»**.

| Pole | Co wpisujesz |
|---|---|
| **Qty** / **Unit** | Ile mięsa kupić |
| **Supplier** | Dostawca (z listy kontrahentów) |
| **Date** (Planned date) | Kiedy surowiec przyjedzie |

Kliknąć **➕**.

**Na co patrzeć:** data dostawy musi być **wcześniej** niż data
przetwórstwa. Nie da się zaplanować przetwórstwa na 01.12, jeśli mięso
przyjedzie 03.12.

### Krok 5. Etapy produkcji (najważniejsze)

Blok **«⚙️ Production stages»**. Dla jednej pozycji tworzy się **kilka
wierszy etapów** — po jednym na każdą operację.

#### Cztery typy etapów

| Na ekranie | Co to jest | Maszyna? | Godziny wliczają się w obciążenie? |
|---|---|---|---|
| **Verwerking** (process) | Przetwórstwo na maszynie (VEMAG, CAVECO, Ishida…) | **tak** | **tak** |
| **Handmatig portioneren** (pack_manual) | Ręczne porcjowanie przy przenośniku | **nie** | **nie** |
| **Verpakken** (pack) | Pakowanie na maszynie (CAVECO / ProSeal) | **tak** | **tak** |
| **Etiketteren** (label) | Etykietowanie (Oktopus MAX 1–4) | **tak** | **tak** |

#### Jak wypełniać

| Pole | Na co uważać |
|---|---|
| **Stage** | Typ etapu (patrz tabela wyżej) |
| **Packaging** | Rodzaj opakowania (obowiązkowy przy `pack_manual`, `pack`, `label`) |
| **Machine** | Maszyna. **Przy `Handmatig portioneren` ukryte** — tam nie ma maszyny |
| **Qty** | Ile kg przechodzi przez ten etap |
| **Hours** | Godziny. **Liczą się automatycznie** = Qty / wydajność maszyny. Można poprawić ręcznie |
| **People** | Tylko przy `Handmatig portioneren` — ilu ludzi przy przenośniku |
| **Person-hours** | Tylko przy `Handmatig portioneren` | godzinoludzie |
| **Date** | Data wykonania |
| **Shift** | Zmiana: 1 albo 2 |

Kliknąć **➕**.

#### Główna zasada o ręcznym porcjowaniu

> **Ręczne porcjowanie idzie RÓWNOLEGLE z przetwórstwem** — ludzie stoją przy
> przenośniku w czasie produkcji tej samej kiełbasy. Jego godziny to więc
> **te same godziny, co u maszyny**.

Co z tego wynika:
1. Przy etapie `Handmatig portioneren` **nie ma maszyny** i **nie ma godzin
   maszyny**.
2. Te godziny **NIE wliczają się w obciążenie maszyny** (inaczej byłoby
   podwójne liczenie).
3. Zamiast godzin maszyny prowadzimy **liczbę ludzi** i **godzinoludzie**.
4. Data i zmiana są **te same**, co przy przetwórstwie.

Na liście taki wiersz jest podświetlony na żółto z dopiskiem
«parallel — not counted in machine load».

#### Przykład: pozycja 500 kg kiełbasy, wysyłka 04.12

| Etap | Opakowanie | Maszyna / ludzie | Data | Co wpisujesz |
|---|---|---|---|---|
| Verwerking | — | VEMAG HP30E | 01.12, zmiana 1 | Qty 500, Hours 4,2 (auto) |
| Handmatig portioneren | Plastic | 3 osoby | 01.12, zmiana 1 | Qty 300, People 3, Person-hours 24 |
| Handmatig portioneren | Aluminium | 2 osoby | 01.12, zmiana 1 | Qty 200, People 2, Person-hours 16 |
| Verpakken | Plastic | CAVECO-2 | 02.12, zmiana 2 | Qty 300, Hours 3 (auto) |
| Verpakken | Aluminium | ProSeal | 02.12, zmiana 2 | Qty 200, Hours 2 (auto) |
| Etiketteren | Plastic | Oktopus MAX [1] | 03.12, zmiana 1 | Qty 300, Hours 1 |
| Etiketteren | Aluminium | Oktopus MAX [2] | 03.12, zmiana 1 | Qty 200, Hours 1 |

### Krok 6. Wysyłka

Blok **«🚚 Shipment»**.

| Pole | Co wpisujesz |
|---|---|
| **Qty** | Ile wyjeżdża (podstawia się z pozycji) |
| **Packaging** | Rodzaj opakowania |
| **Transport** | Transport / przewoźnik |
| **Date** | Data wysyłki (podstawia się z pozycji) |

Kliknąć **➕**.

### Krok 7. Fakt i brak (gdy robota gotowa)

Gdy etap jest wykonany, w ogólnej liście **⚙️ Production** (lub w karcie)
zaznaczasz fakt:
- ile **weszło** (input),
- ile **wyszło** (output),
- ile **braku** (defect) i **dlaczego** (defect reason),
- ile **odpisano** (write-off) i **zwrócono** (return).

W karcie zamówienia przy każdej pozycji widać:
**Plan · Done · Defect · Write-off · Return · Yield %** (uzysk).

**Yield % = wyjście / wejście × 100.** Jeśli uzysk spada — to powód, żeby
sprawdzić maszynę (brak z konkretnej maszyny = powód, żeby ją oddać na
serwis).

---

## 5. Obciążenie maszyn — jak to czytać

Menu **📊 Machine load** (`/planning/load`).

To siatka: **wiersze = maszyny**, **kolumny = dni tygodnia**.

### Co jest w komórce

```
50%                ← procent obciążenia
Worst 500kg 4.2h   ← co jest zaplanowane
Σ 4.2h             ← suma godzin danego dnia
−8h                ← ile godzin niedostępnych (awaria/OH)
```

### Procent obciążenia

```
% = zajęte / (16 h − niedostępne)
```

- **16 h** — wydajność maszyny na dzień (2 zmiany × 8 godzin).
- **Niedostępne (−8h)** — dzień, w którym maszyna stanęła: awaria (🔧),
  OH (🔩), serwis innego wyposażenia (🛠). Taki dzień zabiera jedną zmianę.

### Kolor komórki

| Kolor | Znaczenie |
|---|---|
| pusto / szary | nic nie zaplanowane |
| zielony | do 50 % |
| żółty | 50–80 % |
| pomarańczowy | 80–100 % |
| czerwone tło | **konflikt** — jest plan I tego dnia awaria/OH |

### Oznaczenia (ikony)

| Ikona | Co oznacza |
|---|---|
| 🔧 | Awaria (zgłoszenie) |
| 🔩 | OH / plan serwisu |
| 🛠 | Serwis innego wyposażenia (MRO) |
| 🔴 | Przeciążenie (>16 h jednego dnia) |
| ⚠️ | Zdublowany numer werkorder |

### Prognoza (Forecast)

Menu **📈 Forecast** — mapa ciepła na 1–12 tygodni naprzód. W komórce jest
**procent**, w podpowiedzi (najedź myszą) godziny: zajęte / dostępne, wolne,
przeciążenie.

### KPI

Menu **📉 KPI** — za miesiąc: wykorzystanie maszyn (zaplanowane godziny /
wydajność), top maszyn według godzin, podział na dni.

---

## 6. Przeniesienie obciążenia (gdy maszyna stanie)

To główna czynność planisty przy problemach.

### 6.1. Przeniesienie jednego etapu

1. W karcie zamówienia (albo na liście Production) znaleźć dany etap.
2. Kliknąć przycisk **«↔ Move»** (Przenieś).
3. Pokaże się okno z **wolnymi godzinami wszystkich maszyn na tę datę**:
   ```
   VEMAG HP30E — 8 h free (current)     ← bieżąca maszyna
   VEMAG HP30E №2 — 16 h free
   CAVECO-2 — 16 h free
   ...
   ```
4. Wybrać **nową maszynę**, ewentualnie **nową datę** i **zmianę**.
5. W polu **Reason** (Powód) napisać, dlaczego przenosimy:
   `storing` (awaria), `OH` (serwis), `overload` (przeciążenie).
6. Kliknąć **«Move»**.

Co się dzieje:
- godziny schodzą ze starej maszyny i dnia;
- godziny wchodzą na nową maszynę i dzień;
- zapis idzie do dziennika (kto, co, kiedy, dlaczego);
- przychodzi powiadomienie o przeniesieniu.

### 6.2. Przeniesienie kilku etapów naraz

Menu **⚙️ Production**:
1. Zaznaczyć ptaszki przy wybranych wierszach (albo «Select all»).
2. W bloku **«↔ Move selected»** wybrać maszynę, datę, zmianę i powód.
3. Kliknąć **«Move»** — wszystkie zaznaczone etapy jadą razem.

---

## 7. Co robić przy awarii — krok po kroku

1. Przychodzi zgłoszenie (Storingen) → na obciążeniu maszyn przy tej maszynie
   tego dnia pojawia się **🔧** i, jeśli jest plan, **czerwone tło**.
2. Otwórz **📋 Customer orders** i znajdź zamówienia z tą maszyną
   (albo otwórz **⚙️ Production** i filtruj po maszynie).
3. Kliknij **«↔ Move»** przy każdym poszkodowanym etapie.
4. W oknie przenoszenia patrz na **free hours** — wybierz maszynę, która ma
   dość godzin.
5. W powodzie wpisz `storing` — potem w dzienniku będzie widać, dlaczego plan
   się zmienił.
6. Stanęła cała część zakładu — użyj **przenoszenia zbiorczego** (pkt 6.2).

---

## 8. Na co zwracać uwagę (czerwone flagi)

| Co widzisz | Co to znaczy | Co robisz |
|---|---|---|
| **⚠️ Not enough free capacity before the shipment date** (żółta informacja w karcie zamówienia) | Zamówienie nie mieści się w wydajności do daty wysyłki | Dodać maszynę, przesunąć etapy wcześniej albo przesunąć datę wysyłki |
| **Shipment date is in the past** (czerwona informacja) | Data wysyłki już minęła | Zamknąć zamówienie (done/cancelled) albo przesunąć datę |
| Komórka **czerwona** (🔧 + plan) | Jest zaplanowana robota, a maszyna stanęła | Przenieść etap (patrz pkt 6) |
| **🔴** (overload) | Ponad 16 h jednego dnia | Rozłożyć na inny dzień albo inną zmianę |
| **⚠️** (duplicate plan) | Ten sam numer werkorder stoi dwa razy | Sprawdzić — prawdopodobnie duplikat |
| **Yield %** niższy niż zwykle | Dużo braku / strat | Zobaczyć defect przy etapach; jeśli to wina maszyny — oddać na serwis |
| Zakup z datą **po** dacie przetwórstwa | Surowiec przyjedzie za późno | Przesunąć przetwórstwo albo przyspieszyć zakup |
| Wiersz `Handmatig portioneren` z godzinami maszyny | Podwójne liczenie | Nie może tak być: przy tym etapie nie wpisuje się godzin maszyny |

---

## 9. Częste błędy

1. **Zapomniany rodzaj opakowania** przy etapach `Verpakken` / `Etiketteren`.
   Bez tego nie widać, która linia co robi.
2. **Godziny wpisane ręcznie, choć norma jest.** Jeśli maszyna ma wydajność
   (kg/h), godziny liczą się same — lepiej zaufać obliczeniu i poprawić tylko
   w wyjątkowej sytuacji.
3. **Ręczne porcjowanie ustawione na osobny dzień.** Idzie **tego samego dnia
   i tej samej zmiany**, co przetwórstwo.
4. **Godzinoludzie policzone jako godziny maszyny.** Nie: `People × godziny`
   to nakład pracy, to nie wchodzi w obciążenie maszyny.
5. **Nie wybrano `Fulfilment = From stock`**, choć produkt jest już na stanie.
   System czeka wtedy na produkcję, której nie będzie.
6. **Nie uzupełniono wydajności maszyn.** Bez tego godziny to wróżenie.
7. **Nie odnotowano faktu** (brak/uzysk). Wtedy KPI i Yield % kłamią.

---

## 10. Krótkie zasady (powiesić na ścianie)

**Zawsze:**
- Zamówienie = nagłówek + pozycje. Numer nadaje się sam.
- Każda pozycja ma datę wysyłki i rodzaje opakowań.
- Ręczne porcjowanie = ten sam dzień i zmiana co przetwórstwo, i **bez godzin
  maszyny**.
- Pakowanie i etykietowanie mają każdy swój rodzaj opakowania.
- Przed planowaniem patrzymy na **obciążenie maszyn**.
- Przeniesienie etapu zawsze z powodem (storing / OH / overload).

**Nigdy:**
- Nigdy nie dodajemy godzin ręcznego porcjowania do obciążenia maszyny.
- Nigdy nie planujemy przetwórstwa przed przyjazdem surowca.
- Nigdy nie zostawiamy zamówienia bez daty wysyłki.
- Nigdy nie ignorujemy czerwonej komórki na obciążeniu maszyn.

---

## 11. Słownik: jak pozycje nazywają się na ekranie

| Po rosyjsku | Na ekranie (NL/EN) | Gdzie |
|---|---|---|
| Zamówienie klienta | Customer order | 📋 Customer orders |
| Pozycja zamówienia | Line | karta zamówienia |
| Rodzaj | Kind | pozycja |
| Typ | Type | pozycja |
| Rodzaj opakowania | Packaging type | pozycja / etap |
| Zakup surowca | Raw material purchase | karta zamówienia |
| Przetwórstwo | Verwerking (process) | etap |
| Ręczne porcjowanie | Handmatig portioneren (pack_manual) | etap |
| Pakowanie | Verpakken (pack) | etap |
| Etykietowanie | Etiketteren (label) | etap |
| Wysyłka | Shipment | karta zamówienia |
| Maszyna | Machine | wszędzie |
| Godziny | Hours | etap |
| Zmiana | Shift (1 / 2) | etap |
| Ludzie | People | ręczne porcjowanie |
| Godzinoludzie | Person-hours | ręczne porcjowanie |
| Przenieś | ↔ Move | etap |
| Obciążenie maszyn | Machine load | 📊 Machine load |
| Wolne | free | obciążenie maszyn |
| Przeciążenie | Overload 🔴 | obciążenie maszyn |
| Awaria | Breakdown 🔧 | obciążenie maszyn |
| Serwis | Maintenance 🔩 | obciążenie maszyn |
| Brak | Defect | fakt etapu |
| Odpis | Write-off | fakt etapu |
| Zwrot | Return | fakt etapu |
| Uzysk % | Yield % | karta zamówienia |
| Ze stanu | From stock | pozycja (fulfilment) |
| Wyprodukować | Produce | pozycja (fulfilment) |
| Powód | Reason | przeniesienie etapu |

---

## 12. Lista kontrolna zanim puścisz zamówienie

1. Czy każda pozycja ma **datę wysyłki**?
2. Czy każda pozycja ma **rodzaje opakowań** i czy ich suma zgadza się z
   ilością?
3. Czy każda pozycja z `Produce` ma **wszystkie etapy** (przetwórstwo →
   porcjowanie → pakowanie → etykietowanie)?
4. Czy ręczne porcjowanie **nie ma maszyny** i **nie ma godzin maszyny**?
5. Czy **zakup** jest przed przetwórstwem?
6. Czy na **obciążeniu maszyn** nie ma czerwonych komórek i 🔴 na daty tego
   zamówienia?
7. Jeśli gdzieś jest «Not enough free capacity» — zamówienie się nie wyrobi,
   trzeba to rozwiązać teraz.

Jeśli na wszystkie siedem pytań odpowiesz «tak» — zamówienie jest dobrze
ustawione.

---

# DODATEK · wersja 2.20.1.05 (29.11.2026)

Te sekcje dodano po napisaniu podręcznika. Opisują dwie nowe rzeczy:
**import zamówień z Excela** oraz **ekran hali produkcyjnej** — a także
uprawnienia roli «Planista».

---

## 13. Wariant A: import zamówień z Excela (zamiast ręcznego wpisywania)

Jeśli zamówienia przychodzą z **LISA** — nie wpisuj ich ręcznie. LISA potrafi
eksportować do Excela.

1. W LISA: wyeksportuj zamówienia klientów do Excela (lub CSV).
2. W ProMaster: **📋 Customer orders** → **📥 Import from Excel**.
3. Wybierz plik → **«Uploaden en analyseren»**.
4. Pokaże się **podgląd**:
   - kolumny są rozpoznawane automatycznie (`Ordernummer`, `Klant`,
     `Werkorder`, `Artikelcode`, `Omschrijving`, `Aantal`, `Eenheid`,
     `Leverdatum`, `Lot`);
   - jeśli któraś kolumna trafiła w złe miejsce — popraw ją z listy rozwijanej
     i naciśnij **«Opnieuw analyseren»**;
   - widzisz: ile zamówień, ile pozycji, ile **nowych**, ile **już
     zaimportowanych** (zostaną pominięte), błędy i ostrzeżenia;
   - wiersz po wierszu — co dokładnie powstanie.
5. **«Import bevestigen»** — zamówienia są zapisane.

**Co jest importowane:** wyłącznie szkielet — klient, numer zamówienia z LISA,
produkt, ilość, **jednostka**, data dostawy, numer werkorder, partia.

**Czego NIE importuje:** przydziału maszyn, etapów, podziału na opakowania,
ręcznego porcjowania, braków. To Twoja praca.

**Ważne zasady importu:**

| Zasada | Po co |
|---|---|
| Ponowny import tego samego pliku **nie tworzy duplikatów** | zamówienia są wyszukiwane po numerze z LISA, pozycje po numerze wiersza |
| **Jednostka miary pochodzi z pliku** | w LISA bywa jednocześnie kg, szt i paleta. Nigdy nie zakłada się, że to kg |
| Jeśli w pliku brak jednostki — wiersz trafia do **ostrzeżeń** | uzupełnij ją ręcznie na karcie pozycji |
| Rozumie belgijski format: `1.234,56`, daty `28-11-2026` / `2026-12-03` | nie trzeba poprawiać pliku |
| Stary format `.xls` nie jest czytany | zapisz jako `.xlsx` |
| Historia importów jest zachowywana | widać, kto i kiedy wgrywał |

---

## 14. Ekran hali «Werkvloer»: Start / Gereed

**Po co.** Planista wcześniej nie wiedział, że porcjowanie na maszynie się
skończyło i produkt przeszedł dalej — to żyło tylko w głowie operatora. Teraz
jest to zapisane w systemie.

**Gdzie:** **🏭 Werkvloer** (`/planning/floor`) — z myślą o telefonie/tablecie.

Na ekranie dla każdej pozycji zamówienia pokazany jest **cały łańcuch etapów**
dużymi kartami, a przy każdym duży przycisk:

```
⬜ Verwerking      VEMAG HP30E      01.12 · Dienst 1   [▶ Start]
⬜ Handmatig…      👥 3 mensen · 24 manuren            [▶ Start]
⬜ Verpakken       CAVECO-2         02.12 · Dienst 2   [▶ Start]
⬜ Etiketteren     Oktopus MAX [2]  03.12              [▶ Start]
```

**Najważniejsza zasada:**

> **Naciśniesz «Start» przy kolejnym etapie — wcześniejsze etapy tej samej
> pozycji zamkną się automatycznie.**
>
> Skoro następny się zaczął, poprzedni fizycznie się skończył: produkt
> przeszedł na kolejną maszynę. Nie trzeba tego zgłaszać osobno.

Przykład: łańcuch Verwerking → Handmatig portioneren → Verpakken →
Etiketteren. Naciskasz «Start» przy `Verpakken` → `Verwerking` i
`Handmatig portioneren` same zmieniają się w **Gereed**, a `Verpakken`
świeci na zielono ze statusem **«In behandeling»** (w toku).

**Trzy stany etapu:**

| Ikona | Status | Znaczenie |
|---|---|---|
| ⬜ | Gepland | zaplanowane, jeszcze nie rozpoczęte |
| ▶️ | In behandeling | **trwa teraz** |
| ✅ | Gereed | zakończone |

**Przyciski:**
- **▶ Start** — rozpocznij etap (i zamknij poprzednie);
- **✅ Gereed** — zakończ etap;
- **↩ Heropend** — wróć etapem do planu, jeśli zamknięto omyłkowo.

Te same przyciski są w ogólnej liście **⚙️ Production**, tam też widać status
**Bezig** (w toku).

**Filtry na ekranie hali:** po maszynie i po horyzoncie
(1 / 2 / 3 / 7 / 14 dni). Zakończone etapy zostają w łańcuchu wyszarzone —
widzisz postęp.

---

## 15. Uprawnienia roli «Planista»

Login planisty wydaje administrator. Drugiego planistę dodaje się po prostu:
nowy użytkownik z rolą `planner` — uprawnienia wciągają się same.

**Co planista widzi i może:**

| Sekcja | Dostęp |
|---|---|
| Zamówienia klientów (📋), ekran hali (🏭), obciążenie maszyn (📊), produkcja | pełny |
| Import z Excela | tak |
| Maszyny (⚙️) — lista, karta, **norma kg/h** | podgląd |
| Awarie (⚠️ Storingen) | podgląd |
| Kalendarz OH i plany OH (📅) | podgląd |
| Magazyn (📦) — stany gotowego produktu | **tylko podgląd** (żeby zamknąć pozycję ze stanu) |
| Powiadomienia (🔔) i wiadomości (✉️) | tak |
| **Ustawienia, hasła, instalacja gazowa, pozostałe urządzenia** | **zamknięte** |

**Skąd planista bierze informacje:**

1. **Zamówienia klientów** — z LISA (import Excela) albo od kierownictwa.
2. **Co na której maszynie robić** — przydziela sam (etapy).
3. **Prędkość maszyn (kg/h)** — karta maszyny → pole «Planning rate».
   Wypełnia administrator. Z niej godziny liczą się automatycznie.
4. **Co się zepsuło** — sekcja Storingen (czerwona komórka na mapie obciążenia).
5. **Kiedy wypada przegląd** — kalendarz OH (znaczniki 🔧🔩 na mapie obciążenia).
6. **Co już leży w magazynie** — żeby zamknąć zamówienie bez produkcji.

**Czego planista NIE robi:** nie zmienia ustawień, nie dotyka haseł i
użytkowników, nie prowadzi magazynu (tylko podgląda), nie zajmuje się gazem,
prądem ani wodą.
