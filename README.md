# hddList

Aplicație Windows pentru inventarierea diskurilor USB, scrisă în **Python +
PySide6 (Qt 6)**, cu interfață nativă **Windows 11 (Fluent)**. Rulează cu
instalarea Python existentă — fără Visual Studio, fără .NET.

![Interfața aplicației](screenshot.png)

## Funcționalități

- Detectare doar pentru diskuri USB cu volume montate; diskurile interne
  (C:, D:) sunt excluse, iar volumele neformatate sunt ignorate fără erori.
- Strategia de detectare: volum → partiție → disc fizic (CIM/WMI via
  PowerShell), cu filtrare USB pe trei semnale: `BusType` din storage stack
  (`Get-Disk` — prinde și enclosures USB-SATA care se raportează ca SCSI),
  `InterfaceType` / `PNPDeviceID`. Serialele invalide (doar zerouri, tipice
  la enclosures care nu forward-ează serialul real) sunt tratate ca lipsă.
- Identificator stabil bazat pe serialul volumului, cu fallback
  (`volume:<serial>` → `disk:<serial>:<litera>` → `letter:<litera>`), astfel
  încât schimbarea literei nu pierde istoricul.
- Afișează diskurile conectate și cele cunoscute anterior, cu starea conexiunii.
- Păstrează local (SQLite): nume, model, capacitate, spațiu liber/ocupat,
  istoricul conectărilor și ultima structură de fișiere — disponibile și după
  deconectare.
- Scanarea structurii: secvențială, în fundal, cu prioritate redusă, anulată
  la deconectare; pornește automat doar la prima detectare, ulterior manual.
- Arborele se încarcă la cerere, în pagini de maximum 500 de elemente.
- Reparse points sunt ocolite; elementele inaccesibile sunt sărite și numărate.
- Scanările scriu într-o zonă de staging: arborele vechi este înlocuit doar
  după o scanare completă; o scanare anulată sau eșuată îl păstrează intact.
- Detectarea rulează la pornire, la evenimentele Windows de conectare /
  deconectare (`WM_DEVICECHANGE`, event-driven) și manual — fără polling.
- **Nume personalizat și note per disc** (butonul „Editează nume / note…"):
  stocate în baza de date, afișate pe carduri și în detalii; detectarea
  Windows nu le suprascrie. Același dialog permite **ștergerea discului din
  inventar** și **mutarea istoricului** de pe un disc vechi (ex. dinainte de
  reformatare) pe cel curent.
- **Inventar grupat pe disc fizic**: cardurile din sidebar sunt grupate după
  discul fizic (model + serial), nu doar după volum — util când același HDD
  are mai multe partiții/volume. Identitatea fizică supraviețuiește mutării
  discului în alt rack / port USB / alt PC; doar reformatarea o schimbă.
- **Istoricul conectărilor pe sesiuni**: o intrare nouă în istoric apare o
  singură dată per sesiune de conectare (nu la fiecare re-detectare);
  evenimentele USB sunt debouced (o detectare la 2,5 s după ultimul eveniment).
- **Căutare în tot istoricul salvat** (butonul „Căutare…"): caută fișiere /
  foldere după nume în structurile tuturor discurilor (sau doar discului
  selectat), cu calea completă reconstruită — vezi imediat pe ce disc e
  fișierul. Double-click pe un rezultat deschide discul. Rezultatele vin în
  pagini („Încarcă mai multe"), cu filtru pe tip (fișiere / foldere),
  sortare pe coloane, coloana „Ultima scanare" și **export CSV**.
- **Duplicate între discuri** (tab-ul „Duplicate" din căutare): listează
  fișierele cu **același nume ȘI aceeași dimensiune** găsite pe cel puțin
  2 discuri, cu ocurrențele și căile — util ca să identifici copiile de
  backup. Nu necesită discurile conectate.
- **Backup / Despre**: creează backup-uri timestamped ale bazei, listează-le
  și restaurează unul (cu backup de siguranță automat înainte); afișează
  versiunea și calea bazei de date.
- **O singură instanță** (mutex Windows numit) — previne scrierea concurentă
  în aceeași bază; **starea ferestrei** (dimensiune/poziție) este păstrată
  între rulări; **navigare de la tastatură** în lista de discuri
  (Tab, ↑/↓, Enter/Spațiu); indicator permanent în status bar cu discurile
  conectate și scanările în curs.

Căutarea și duplicatele rulează exclusiv pe baza de date salvată — funcționează
și cu discurile deconectate (rezultatele reflectă ultima scanare a fiecărui disc):

![Căutare în istoricul salvat](screenshot-search.png)
- Backup automat al bazei de date înainte de orice migrare de schemă.

Aplicația citește numai metadate (nume, tip, dimensiune), nu conținutul fișierelor.

## Cerințe

- Windows 10 / 11, Python 3.10+ (testat cu 3.14).
- O singură dependență: `PySide6`.

```bat
python -m pip install PySide6
```

Notă Smart App Control: aplicația rulează ca script Python; pe sistemul pe
care a fost dezvoltată, SAC nu a blocat DLL-urile Qt (verificat explicit).

## Lansare

```bat
HddList.bat
```

sau direct:

```bat
pythonw HddList.pyw
```

Nu apare nicio fereastră de consolă. `HddList.bat` verifică dependența
PySide6 și afișează comanda de instalare dacă lipsește.

## Teste

```bat
python -m unittest discover -s tests -v
```

63 de teste pentru repository (inclusiv migrarea de schemă v1→v3 cu backup,
sesiuni de conectare, administrare discuri, backup/restaurare, meta utilizator,
căutare paginată cu filtru pe tip și duplicate), scanner, detector și conversia
tick-uri .NET, cu fake-uri (fără hardware real).

Verificare rapidă (detectare + interfață 5 secunde):

```bat
python -m hddlist --self-test
```

## Structura proiectului

```text
hddlist/
  app.py         interfața Qt (fereastră, carduri grupate pe disc fizic,
               arbore lazy, istoric, single-instance, starea ferestrei)
  dialogs.py     dialoguri: editare disc (nume/note/ștergere/fuziune),
               căutare paginată + duplicate, backup/despre
  __main__.py    entry point + --self-test
  repository.py  SQLite (schema compatibilă cu versiunea C# originală)
  detector.py    detectare USB volum → partiție → disc (CIM/PowerShell)
  scanner.py     scanare structură iterativă, prioritate redusă, anulabilă
  devnotify.py   notificări WM_DEVICECHANGE prin ctypes (fără polling)
  models.py      modele de date
  formatting.py  formatare bytes / date (partajat)
  ticks.py       conversie tick-uri .NET ↔ datetime
tests/           teste unittest cu fake-uri
HddList.pyw      lansator fără consolă
HddList.bat      lansator cu verificarea dependenței
```

## Stocare

Baza de date este creată în:

```text
%LOCALAPPDATA%\HddList\hddlist.db
```

Schema pornește de la cea a versiunii C# originale (inclusiv formatul de
timp .NET ticks), deci istoricul și structurile scanate anterior de versiunea
C# sunt preluate automat. Versiunea curentă a schemei este **v3**:
- **v2**: coloanele `custom_name` și `notes` pe tabela `drives`;
- **v3**: coloanele `connected` (starea conexiunii) și `physical_id`
  (identitatea discului fizic, pentru gruparea în inventar), cu backfill
  automat din serialul/modelul existente.

Migrarea este automată la pornire, cu backup prealabil
(`hddlist.backup-<timestamp>.db` în același folder). Backup-urile folosesc
API-ul SQLite (consistent chiar și în modul WAL), iar restaurarea curăță
fișierele sidecar `-wal`/`-shm`.
