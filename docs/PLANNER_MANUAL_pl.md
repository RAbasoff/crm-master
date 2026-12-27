# Instrukcja modułu planisty (Werkplanning) — ProMaster CRM

**Dla kogo:** dla planisty (Łukasz / Lukas), który planuje produkcję w zakładzie Moeskroen, obsługuje zamówienia klientów, importuje pliki Excel (EOY / LISA), kontroluje obciążenie maszyn i nadzoruje hale produkcyjną.

> **Aktualne wydanie — wersja 2.20.15.01 (2026-12-27):** całkowicie dostosowane do nowego pulpitu planisty, uproszczonego menu (5 zakładek), rzetelnego obliczania obciążenia maszyn według działów z szybkim dodawaniem zadania po kliknięciu w komórkę, szybkiego wyboru linii oraz inteligentnego importu plików Excel (kalendarz macierzysty + eksport LISA).

---

## 1. Przegląd i najważniejsze usprawnienia

Moduł **Werkplanning** łączy w jednym miejscu zamówienia klientów, plan produkcji na poszczególne dni, obciążenie maszyn, awarie i przeglądy (OH) oraz raportowanie z hali.

**Najważniejsze zmiany w tej wersji:**
1. **Osobisty ekran startowy na stronie głównej (`/`) dla planisty:** zaraz po zalogowaniu widać produkcję na dziś i jutro, obciążenie maszyn według działów, listę maszyn niedostępnych (awarie i OH) oraz dostawy planowane w ciągu najbliższych 7 dni.
2. **Przejrzyste menu z 5 głównymi zakładkami:**
   - **📅 Weekplanning** (`/planning`)
   - **🔥 Machinebelasting** (`/planning/load`)
   - **📋 Klantorders** (`/planning/orders`)
   - **🏭 Werkvloer** (`/planning/floor`)
   - **📊 Rapports** (`/planning/plan-vs-fact`)
3. **Rzetelne obciążenie maszyn:** dni robocze poniedziałek–piątek (weekendy domyślnie `0u`, z opcją włączenia), uwzględnianie rzeczywistego statusu maszyny (`Defect`, `OH`, `Offline`), stare i wstrzymane (`paused`) zgłoszenia nie blokują już nieskończenie przyszłych tygodni, a całość jest pogrupowana według działów.
4. **Szybkie planowanie jednym kliknięciem:** kliknięcie **`+`** w dowolnej komórce na mapie obciążenia otwiera formularz szybkiego dodania zadania na tę maszynę i dzień, a na stronie **Productie** dostępne są przyciski szybkiego wyboru linii.
5. **Inteligentny import plików Excel:** automatycznie rozpoznaje zarówno **kalendarz macierzysty** (taki jak `EOY PLANNING LUKASZ.xlsx`), jak i **eksport produkcji z LISA zawierający `Werkorder`** (bez wymaganego osobnego numeru zamówienia).

---

## 2. Ekran startowy (Dashboard `/`) i menu

Po zalogowaniu otwiera się osobisty pulpit planisty (**`/`**). Na górze znajdują się 4 karty ze wskaźnikami:
- **PRODUCTIE VANDAAG** — liczba zadań zakończonych i w toku na dziś oraz ostrzeżenie o zaległych zadaniach.
- **GEPLAND MORGEN** — produkcja zaplanowana na jutro.
- **MACHINES VANDAAG** — ile maszyn produkcyjnych jest wolnych, zajętych lub niedostępnych.
- **OPEN KLANTORDERS** — otwarte zamówienia klientów i dostawy w ciągu najbliższych 7 dni.

Poniżej:
- **Przyciski szybkiego dostępu:** Weekplanning, Machinebelasting, Nieuwe productie, Klantorders, Excel importeren, Werkvloer.
- **Productie vandaag & morgen:** lista zadań na dziś i jutro z bezpośrednimi przyciskami **▶ Start** i **✅ Gereed**.
- **Snel plannen per lijn / machine:** szybkie skróty do najważniejszych linii (CAVECO 1–5, ProSeal, Oktopus 3–4, Vulbus 1–2, Seydelman).
- **Machinebezetting vandaag** według działów oraz blok **Niet beschikbaar vandaag** (wyłącznie aktywne awarie i przeglądy OH).
- **Verwachte leveringen (komende 7 dagen)** — planowane dostawy na najbliższy tydzień.

---

## 3. Ustawienia jednorazowe (wykonywane przez administratora / szefa UR)

Aby godziny liczyły się automatycznie, a na listach nie było zbędnego sprzętu, administrator raz ustawia 3 parametry na karcie maszyny (**Machines** → **Edit**):

1. **Meenemen in planning (ptaszek na karcie maszyny):**
   - W planowaniu domyślnie uczestniczy **50 maszyn i linii produkcyjnych**.
   - 16 urządzeń pomocniczych, testowych lub wycofanych z eksploatacji (`Test Machine`, `Lift Gunter`, `Draaitafel`, `Metaaldetector`, `Snelport`, `Vriestoennel`, `STEEN` oraz stare piece `offline`) jest wyłączonych w module planowania, ale pozostaje widocznych w rejestrze maszyn.
2. **Dagcapaciteit (planning) — dzienna wydajność zmiany:**
   - Domyślnie maszyna korzysta z wybranej na mapie liczby godzin (`8u`, `10u`, `12u`, `14u` lub `16u` = 2 zmiany).
   - Jeśli dana linia ma własny wymiar czasu (np. 8 lub 12 godzin dziennie), administrator wpisuje go w polu **Dagcapaciteit (planning)**.
3. **Planning rate (`Plan snelheid` — norma wydajności):**
   - Dla obróbki i przygotowania wpisuje się normę w **kg/uur** (`Seydelman` 6000 kg/u, `Ghunter Trommel` 150 kg/u, `Rhule menger` 160 kg/u, `TREIF Argon` 3500 kg/u, `Vulbus 2` 8700 kg/u).
   - Dla pakowania i etykietowania — w **st/uur** (`CAVECO 1` 600 st/u, `CAVECO 2–5` 1020 st/u, `ProSeal` 1200 st/u, `Oktopus MAX` 3900 st/u).
   - System automatycznie sprawdza zgodność jednostek (`kg` lub `st`) podczas obliczania godzin.

---

## 4. Mapa obciążenia maszyn (`Machinebelasting` — `/planning/load`)

Na ekranie **🔥 Machinebelasting** cały tydzień widoczny jest w przekroju 5 działów zakładu Moeskroen:
- 🥩 **Werkvoorbereiding** (przygotowanie / mięsień / kutier / tumbler)
- 🔥 **Warme bereiding** (piece Rational / Cretel / Henkelman)
- ❄️ **Koude bereiding** (CAVECO 1–3)
- 📦 **Warm inpak & verpakking** (CAVECO 4–5, ProSeal, Ishida, TREIF Argon)
- 🏷️ **Logistiek & etikettering** (Oktopus MAX 1–4, BAND ALL)

### Jak obliczane jest obciążenie
- **Dni robocze:** domyślnie **poniedziałek–piątek**. Sobota i niedziela pokazują `—` (`0u`), chyba że zaznaczysz **Weekends meetellen**. Zaplanowanie pracy w weekend od razu pokazuje nadgodziny.
- **Wydajność dzienna:** przełącznik u góry `8u / 10u / 12u / 14u / 16u`.
- **Rzeczywista dostępność:**
  - Jeśli maszyna ma status **Defect** lub **Onderhoud (OH)** (np. `Oktopus MAX [1]` — defect, `Oktopus MAX [2]` — onderhoud), jej dostępna wydajność wynosi `0u`.
  - Aktywna otwarta awaria blokuje tylko dzień awarii i dzisiaj (do przewidywanego terminu naprawy, jeśli jest podany); **zgłoszenia wstrzymane (`paused`)** pokazują ostrzeżenie, ale nie blokują bez potrzeby wszystkich kolejnych tygodni.
  - Zaplanowany przegląd **OH** (`Onderhoudskalender`) automatycznie odejmuje zaplanowane godziny (8 h dziennie lub 0 h przy kilku przeglądach jednego dnia).
- **Podział na zmiany:** jeśli zadania mają przypisany Shift 1 lub Shift 2, w komórce od razu widać `S1: 4u` i `S2: 6u`.

### Filtry i tryby
- **Department:** filtr jednego działu lub `Alle`.
- **Alleen bezet / storingen:** ukrywa całkowicie wolne i sprawne maszyny.
- **Alle machines:** opcjonalnie pokazuje wszystkie 66 maszyn.
- **🔒 Strikte modus:** blokuje zapisanie zadania w dniu awarii/OH bez świadomego zaznaczenia *Forceren*.

### Szybkie planowanie przez kliknięcie w komórkę (przycisk `+`)
1. Kliknij **`+`** w wybranej komórce maszyny i dnia — otworzy się okno **Snel inplannen op machine** z wpisaną maszyną i datą.
2. Wpisz **Product** (np. `LIDL Roulade Kalkoen Kastanje 500g`).
3. Wpisz **Aantal** i **Eenheid** (np. `12000` i `kg`).
4. Pole **Uren** obliczy się automatycznie według normy maszyny (np. `12000 ÷ 6000 = 2u`). Jeśli jednostka nie pasuje do normy maszyny, pojawi się żółte ostrzeżenie.
5. Opcjonalnie wybierz zmianę (`Shift 1 (08–16)` lub `Shift 2 (16–24)`) i kliknij **Opslaan**.

### Przenoszenie metodą przeciągania (Drag & Drop)
Każdy zaplanowany blok można przeciągnąć myszką na inny dzień lub inną maszynę.

---

## 5. Planowanie produkcji i szybki wybór linii (`Productie` — `/planning/production`)

Na stronie **Productie** dodaje się i edytuje zadania produkcyjne:
1. Nad formularzem znajduje się pasek **⚡ Snelkeuze lijn** (`CAVECO 1–5`, `CAVECO Skin`, `ProSeal`, `Oktopus 3/4`, `Vulbus 1/2`, `Seydelman`, `Gunter 1/2`, `TREIF Argon/+`, `Ishida`, `MHS Slicer`, `CRETEL`, `Boldt`) — jedno kliknięcie wybiera maszynę i jednostkę.
2. Lista **Machine** jest pogrupowana według działów i pokazuje status (`[Defect]`, `[OH]`) oraz wydajność.
3. **Ochrona przed pustymi godzinami:** próba zapisu zadania na maszynie z `0` godzinami wywoła ostrzeżenie, że na mapie obciążenia pokaże się jako `0u`.
4. Pod formularzem na bieżąco widać aktualne **Machinebelasting** dla wybranej daty oraz wolne okna w tygodniu.
5. W tabeli można zaznaczyć kilka pozycji i zbiorczo zmienić ich status lub przenieść je na inną maszynę (`↔ Move selected`).

---

## 6. Inteligentny import z Excela (`/planning/orders/import`)

Kliknij **📥 Excel** w górnym pasku menu lub **Excel importeren** na pulpicie. Obsługiwane są pliki `.xlsx`, `.xlsm`, `.csv` — system sam rozpoznaje jeden z **3 formatów**:

1. **Kalendarz macierzysty (jak `EOY PLANNING LUKASZ.xlsx`):**
   - Automatycznie rozpoznaje arkusz, w którym wiersze to artykuły, a kolumny to daty.
   - Od razu pokazuje podsumowanie: ile dni, artykułów i nowych wierszy produkcji znaleziono.
   - Wybierz jednostkę (`st` lub `kg`) i opcjonalnie domyślną maszynę, a następnie kliknij **Importeren in productieplanning**.
   - **Ponowny import jest bezpieczny:** pozycje już zaplanowane na dany dzień są oznaczane jako `al gepland` i pomijane bez tworzenia duplikatów.
2. **Eksport produkcji z LISA (jak `TEST PLANNING 2026 - 30 November.xlsx`):**
   - Automatycznie rozpoznaje `Werkorder`, `Artikel`, `Omschrijving`, `Aant.P`, `Eh`, `Einddat.` i `Lot`.
   - Nie wymaga osobnego numeru zamówienia: każdy wiersz jest powiązany ze swoim `Werkorder` (`WO-26163817`).
3. **Zamówienia klientów z LISA / Excel / CSV:**
   - Tworzy zamówienia (`KO-JJJJMMDD-NNNN`) i ich pozycje. Na karcie zamówienia można podzielić ilość według opakowań (`Plastic`, `Aluminium`) oraz utworzyć etapy produkcji z kontrolą terminu dostawy.

---

## 7. Ekran hali produkcyjnej (`Werkvloer` — `/planning/floor`)

Na ekranie **🏭 Werkvloer** operatorzy na hali (na telefonie lub tablecie) widzą zadania na dziś i najbliższe dni:
- Duże przyciski **▶ Start** i **✅ Gereed**.
- Naciśnięcie **▶ Start** na kolejnym etapie (np. `Verpakken`) automatycznie zamyka poprzedni etap tego zamówienia jako gotowy.
- Planista od razu widzi rzeczywisty postęp pracy na hali.

---

## 8. Raporty, KPI i prognoza (`Rapports` — `Plan vs Werkelijk`, `KPI`, `Maand`, `Prognose`)

- **KPI (`/planning/kpi`):** pokazuje zakupy, produkcję, wysyłki oraz **łączne wykorzystanie wszystkich maszyn produkcyjnych w miesiącu**, a także tabelę **Machinebezetting deze maand** dla każdej maszyny i wykres dzienny. Jeśli nie wpisano jeszcze godzin na maszynach, wyświetlana jest czytelna wskazówka zamiast pustych zer.
- **Prognose (`/planning/load/forecast`):** prognoza na 4 lub 8 tygodni do przodu dla każdej maszyny, z rzetelnym wyliczaniem przeciążenia oraz **Beste vrije vensters** wyłącznie w dni robocze (pon–pt).
- **Plan vs Werkelijk (`/planning/plan-vs-fact`):** porównanie planu z wykonaniem (produkcja, braki, odpisy, godziny) z eksportem do **Excel** i **PDF**.

---

## 9. Magazyn planisty (`/warehouse/planner-voorraad`)

Magazyn fabryczny planisty (`Magazijn CM` / `Inkomende frigo`) jest ściśle oddzielony od magazynu technicznego UR (`Magazijn Techniek (MT)`), dzięki czemu surowce i opakowania nigdy nie mieszają się z częściami zamiennymi.

---

## 10. Najczęstsze pytania i rozwiązywanie problemów

- **Dlaczego przy zadaniu widnieje `— u` (brak godzin)?** Podczas dodawania nie wpisano godzin, a maszyna nie ma uzupełnionej normy `Plan snelheid`. Wpisz normę na karcie maszyny lub uzupełnij godziny ręcznie w **Productie**.
- **Dlaczego maszyna ma `0u` dostępnej wydajności?** Maszyna ma status `broken` (Defect), `maintenance` (OH) lub `offline`, albo w tym dniu trwa aktywna awaria / przegląd OH. Przyczyna jest widoczna po lewej stronie wiersza na **Machinebelasting** oraz w bloku **Niet beschikbaar vandaag** na pulpicie.
- **Czy można zaplanować zadanie w dniu awarii lub OH?** Tak — wystarczy zaznaczyć **Forceren / Toestaan bij storing** w formularzu. Przy włączonym trybie ścisłym (**Strikte modus**) wymaga to świadomego zaznaczenia tego pola.
- **Co jest niedostępne dla roli Planner?** Ścisły podział uprawnień: planista nie widzi haseł, planów przeglądów UR, faktur, ustawień systemu ani magazynu technicznego MT.
