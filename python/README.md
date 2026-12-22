# HddList — versiunea Python/Tkinter

Varianta Python a aplicației HddList, rulată cu instalarea Python existentă,
fără Visual Studio. O singură dependență externă: **ttkbootstrap** (pur Python,
peste ttk/Tkinter — nu adaugă binare native, deci nu introduce risc nou
pentru Smart App Control).

Interfața folosește tema **bootstrap-light** (ttkbootstrap 2.x): butoane cu
hover, bare de progres tematice, Treeview stilizat, ToolTip-uri, scrollbar-e
moderne — layout identic cu versiunea C# (carduri de discuri, detalii,
structură lazy, istoric).

## Instalare dependență (o singură dată)

```bat
python -m pip install ttkbootstrap
```

## Lansare

```bat
python\HddList.bat
```

sau direct:

```bat
pythonw python\HddList.pyw
```

Nu apare nicio fereastră de consolă. Smart App Control nu blochează scripturile
Python locale (nu există DLL-uri nesemnate de încărcat).

## Teste

```bat
cd python
python -m unittest discover -s tests -v
```

29 teste (repository, scanner, detector, conversie tick-uri .NET), rulate cu
fake-uri, fără hardware real.

## Verificare rapidă (detectare + UI 4 secunde, fără instalare):

```bat
cd python
python -m hddlist --self-test
```

## Structură

- `hddlist/repository.py` — SQLite, schema identică cu versiunea C#
  (`%LOCALAPPDATA%\HddList\hddlist.db`); backup automat înainte de migrarea
  schemei; scanările trec printr-o zonă de staging — arborele vechi rămâne
  intact dacă o scanare e anulată sau eșuează.
- `hddlist/detector.py` — volum → partiție → disc fizic (CIM/PowerShell);
  doar USB; identificator stabil `volume:<serial>` cu fallback-uri.
- `hddlist/scanner.py` — parcurgere iterativă, prioritate redusă, ocolește
  reparse points, numără erorile (max 50 reținute), anulare cooperativă.
- `hddlist/devnotify.py` — notificări `WM_DEVICECHANGE` event-driven
  (fără polling de sistem).
- `hddlist/app.py` — UI Tkinter; arbore încărcat lazy, în pagini de 500;
  scanare automată doar la prima detectare, ulterior manuală.

## Datele existente

Versiunea Python folosește exact baza de date a versiunii C# (inclusiv
formatul de timp .NET ticks), deci istoricul și structurile scanate anterior
sunt păstrate și preluate automat.
