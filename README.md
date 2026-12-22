# hddList

Aplicație Windows pentru inventarierea diskurilor USB, scrisă în **Python +
PySide6 (Qt 6)**, cu interfață nativă **Windows 11 (Fluent)**. Rulează cu
instalarea Python existentă — fără Visual Studio, fără .NET.

![Interfața aplicației](screenshot.png)

## Funcționalități

- Detectare doar pentru diskuri USB cu volume montate; diskurile interne
  (C:, D:) sunt excluse, iar volumele neformatate sunt ignorate fără erori.
- Strategia de detectare: volum → partiție → disc fizic (CIM/WMI via
  PowerShell), cu filtrare USB pe `InterfaceType` / `PNPDeviceID`.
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

29 de teste pentru repository, scanner, detector și conversia tick-uri .NET,
cu fake-uri (fără hardware real).

Verificare rapidă (detectare + interfață 5 secunde):

```bat
python -m hddlist --self-test
```

## Structura proiectului

```text
hddlist/
  app.py         interfața Qt (fereastră, carduri, arbore lazy, istoric)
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

Schema este cea a versiunii C# originale (inclusiv formatul de timp
.NET ticks), deci istoricul și structurile scanate anterior de versiunea C#
sunt preluate automat. Înainte de orice migrare de schemă se creează un
backup `hddlist.backup-<timestamp>.db` în același folder.
