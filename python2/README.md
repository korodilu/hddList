# HddList — versiunea Qt (PySide6)

Varianta paralelă cu cea Tkinter (`../python`), cu interfață **Qt 6 / stil nativ
Windows 11 (Fluent)**: carduri cu colțuri rotunjite, badge-uri, bare verzi,
arbore cu chevron-uri native, tabel de istoric cu scrollbar.

**Ambele versiuni folosesc același nucleu logic** din `../python/hddlist`
(repository SQLite, detector USB, scanner, notificări device, formatare) —
nu există cod duplicat; diferă doar stratul de interfață.

## Cerințe

```bat
python -m pip install PySide6
```

Testat pe acest PC: Smart App Control **nu blochează** DLL-urile Qt
(verificat cu o fereastră minimală înainte de dezvoltare). Dacă pe alt PC
apare un blocaj, varianta Tkinter din `../python` rămâne disponibilă.

## Lansare

```bat
python2\HddListQt.bat
```

sau:

```bat
pythonw python2\HddListQt.pyw
```

Verificare rapidă (detectare + UI 5 secunde):

```bat
cd python2
python -m hddlist_qt --self-test
```

## Structură

- `hddlist_qt/app.py` — fereastra Qt: sidebar cu carduri (`DriveCard`),
  detalii, bara „Ocupat", arbore lazy (`QTreeView` + `QStandardItemModel`,
  pagini de 500, marcator de încărcare), istoric (`QTableView`).
- `hddlist_qt/__main__.py` — entry point + `--self-test`.
- Threading: detectia și scanarea rulează în threaduri Python; UI-ul primește
  rezultatele prin semnale Qt (`Bridge`). Evenimentele device sunt drenate
  din coada internă cu un `QTimer` de 250 ms.

## Bază de date

Aceeași ca la celelalte versiuni: `%LOCALAPPDATA%\HddList\hddlist.db`
(schema C# originală, tick-uri .NET). Istoricul și structurile sunt comune
tuturor celor trei interfețe (C#, Tkinter, Qt).
