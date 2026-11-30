# Machineprestaties — normen voor de planning
_Verzameld 2026-11-30 · bronnen: fabrikantenwebsites, datasheets, dealeradvertenties_
_Russische kopie: docs/ПРОИЗВОДИТЕЛЬНОСТЬ_СТАНКОВ.md_

Regel: `Plan snelheid` in de machinekaart = stapuren / aantal.
Eenheid: **kg/u** — VEMAG, Seydelman, Boldt, snijden, mengen, ovens, tunnel;
**st/u** — CAVECO en verpakken/etiketteren/detectoren.

Betrouwbaarheid: **datasheet** — fabrikant · **listing** — dealeradvertentie ·
**derived** — berekening uit fabrieksgegevens (formule in de regel).

## 1. Ingevulde normen

| Machine (CRM) | Model | Norm | Eenheid | Betrouwbaarheid | Bron / aanname |
|---|---|---|---|---|---|
| Vulbus 2 (FILLER), VULBUS 2, Worstsnijmachine | VEMAG HP30E | 8700 | kg/u | listing | «up to 8,700 kg/h» — machineseeker i-21330797, foodmachineryzone. ⚠ Tweede bron (bmgtrade): 40 l/min ≈ **2400 kg/u** — waarschijnlijk werksnelheid. Corrigeer in de kaart |
| Lift Seydelman | Seydelmann AU 200 U (AU200UAGoB) | 6000 | kg/u | datasheet | Datenblatt_AU_200_U_DE.pdf (seydelmann.com): 6.000–16.000 kg/u; ondergrens genomen |
| TREIF Argon | Cube Cutter 3-PE | 3500 | kg/u | listing | machineseeker «TREIF Twister AT (cube cutter, type 3-PE)»: tot 3.5 t/u. ⚔ Identificatie met Twister AT niet 100% — Argon-advertentie toont kamer 550×96×96 mm. Controleer |
| Rhule menger | Rühle MPR 220 | 160 | kg/u | datasheet | multivac-retail.dk flyer: 160 kg/lading, 220 l. Aanname: 1 lading/u |
| Ghunter Trommel 1, Ghunter trommel 2 | Günther tumbler 200 l | 150 | kg/u | datasheet | guenther-maschinenbau.de: trommel 200 l, vulling 70% ≈ 140 l ≈ 150 kg/lading; cyclus niet vastgelegd. Aanname: 1 lading/u |
| RATIONAL (6×GN1/1, gas) | iCombiPro 6-1/1 (Type 61 / 61G) | 30 | kg/u | datasheet + listing | rational-online product-compare JSON + machineseeker: 30 kg max lading/cyclus. Aanname: 1 cyclus/u |
| RATIONAL (10×GN1/1, 18.7 kW) | iCombiPro 10-1/1 (Type 101) | 50 | kg/u | derived | 10 bakken tegenover 6 bij 6-1/1: 10/6 × 30 kg. Kg/cyclus voor 10-1/1 niet gepubliceerd |
| Worst snij machine CUTTING MACHINE | VEMAG TM 203 | 72000 | st/u | datasheet | reiser.com (VEMAG-distributeur): tot 1200 sneden/min. ⚠ Kg/u niet gepubliceerd (hangt van snijdtijd af); bij kg-planning is portiegewicht nodig |
| Gehaaktmachine | VEMAG MMP 220 | 9000 | st/u | listing | machineseeker: tot 150 porties/min. Tweede bron (mmequip): 100 cycli/min = 6000 |
| Hamburger vormmachine | VEMAG FM 250 | 18000 | st/u | datasheet | vemag.de (FM250): tot 300 porties/min. Bij kg-planning is hamburgergewicht nodig |
| MHS Slicer Portion Cutter, Slicer Portion Cutter | MHS PCE70/21KS | 13200 | st/u | datasheet | mhs-schneidetechnik.de PDF: 220 sneden/min (enkel mes); dubbel mes 440/min = 26400 |
| ISHIDA, Ishida Weger | Ishida CCW-R | 7200 | st/u | datasheet | ishida.com: 120 wegingen/min |
| CAVECO - 2..5, Ypsilon | CAVECO Ypsilon Pn-T VG | 1020 | st/u | datasheet | gruppofabbri.com: 17 cycli/min (heat-seal); MAP 10/min = 600. ⚠ Aantal pakken per cyclus niet gepubliceerd — 1 aangenomen; bij 2 kavels dubbel |
| CAVECO Skin, Skin Machine | Ypsilon Pn-T VG-SKIN-H0 | 360 | st/u | datasheet | gruppofabbri.com: 6 cycli/min (skin) |
| ProSeal | ProSeal GT1s | 1200 | st/u | datasheet | proseal.com GT1s: 20 cycli/min (std seal); 5-kavels gereedschap tot 100 pakken/min |
| Vacuüm machine CRETEL | Cretel VA 620/40 | 150 | st/u | datasheet | cretel.com: 15–40 s/cyclus (1.5–4/min); middenwaarde |
| Vacuüm machine WB Henkelman Polar 80 | Henkelman Polar 80 | 200 | st/u | datasheet | henkelman.com: 12–30 s/cyclus (2–5/min); middenwaarde |
| Oktopus MAX [1..4] | VWS Octopus MAX | 3900 | st/u | datasheet | vwsinternational.com: tot 65 pakken/min |
| Metaaldetector IQ4, Q4W45-25-52355D | LOMA IQ4 conveyor | 3600 | st/u | datasheet | loma.com: max 60 pakken/min (Stop-on-Detect) |
| CAVECO - 1, Magic | CAVECO MAGIC 2.0 (VG) | 600 (behouden) | st/u | — | Fabrikant publiceert geen getal («2 identieke kavels — dubbele capaciteit»). Stond al in de DB — niet overschreven |

## 2. Zonder norm — geen gegevens of hulpmachine

| Machine (CRM) | Model | Status |
|---|---|---|
| Vulbus 1 (FILLER), VULBUS 1 | VEMAG HP305 | **niet gevonden** (HP30E = 8700 kg/u; op verzoek over te nemen) |
| Worstmachine (VS227 plus / «Worst maken») | VEMAG VS227 plus | **niet gevonden** (huidige VEMAG-linker CC215 = 3000 worsten/min, andere machine) |
| Guilloitinemachine | VEMAG Guillotine Cutoff | **niet gevonden** |
| BOLDT | Boldt, vleesmolen 5.5–15 kW | **niet gevonden** (Boldt op marktplaatsen alleen mixers/wassers). Ter vergelijking, molens klasse 130 mm: K+G Wetter WW-130 — 3500 kg/u (19 kW); HELTEK/KILIA E130 — 2600 kg/u (17 kW) |
| PentaVac, Penta Vac | Pentavac PENTA 2100 | **niet gevonden** |
| BAND ALL | Bandall BA32/20-30 | **niet gevonden** (verwante BA 24/15-30: 36 cycli/min) |
| Vriestoennel | CES-MP-LIN-4×3×0.66 tunnel | **niet gevonden** |
| LOMA metaaldetector, Metaaldetector, MD304-18278D | LOMA MD304 (IQ3) | **niet gevonden** (model van LOMA-site verdwenen; IQ4 = 60 pakken/min) |
| TREIF Argon+ | MAREL TREIF Argon+ | **niet gevonden** |
| Meat slicer | Nock MBC 330 | **niet gevonden** |
| STEEN | F.P.M. ST 700 | **niet gevonden** (fpm.nl/bandzaag.nl parkdomeinen) |
| SPIE-machine Verbufa | VERBUFA VSP-1 | **niet gevonden** (archiefpagina: alleen 240 kg, 230 V) |
| Lift Gunter, Snelport 1/2, Oven 1–4 NIET MEER GEBRUIKT, Test Machine | — | hulpmachines / niet in gebruik — geen norm nodig |

## 3. Aanvullen met praktijkcijfers

De regels met ⚠ en de «niet gevonden» machines vul je het snelst met
praktijkmetingen: hoeveel kg/st een machine per uur normaal draait. Het
getal staat in de machinekaart («Plan snelheid» + eenheid kg/uur of st/uur)
en de planning pakt het direct op: stapuren = aantal / norm.
