# hddList

Aplicație Windows WPF pentru inventarierea diskurilor USB. Păstrează local numele discului și al volumului, capacitatea totală, spațiul liber/ocupat, istoricul conectărilor și ultima structură de fișiere.

## Funcționalități

- Detectare la pornire, la evenimentele Windows de conectare/deconectare și manual. Nu există polling continuu.
- Recunoaștere pe baza numărului de serie al volumului, astfel încât schimbarea literei nu pierde istoricul.
- Datele diskurilor deconectate rămân disponibile.
- Scanarea structurii pornește automat doar pentru un disk care nu are o scanare salvată; ulterior se poate reporni manual.
- O singură scanare rulează la un moment dat, în fundal și cu prioritate redusă. Scoaterea discului anulează scanarea.
- Structura este stocată în SQLite și încărcată la cerere, în pagini de 500 de elemente.
- Scanările scriu într-o zonă temporară. Arborele anterior este înlocuit numai după o scanare completă; o scanare anulată nu îl deteriorază.
- Linkurile de tip reparse point sunt ocolite. Elemente inaccesibile sunt sărite și numărate ca erori.

Aplicația citește numai metadate: nume, tip și dimensiune. Nu citește conținutul fișierelor.

## Cerințe

- Windows 10 sau Windows 11.
- .NET 8 SDK pentru dezvoltare sau .NET 8 Desktop Runtime pentru rulare.

## Build și teste

```powershell
dotnet restore .\HddList.sln
dotnet build .\HddList.sln -c Release
dotnet test .\tests\HddList.Core.Tests\HddList.Core.Tests.csproj -c Release
dotnet run --project .\src\HddList.App\HddList.App.csproj
```

Publicare ca aplicatie Windows independentă:

```powershell
dotnet publish .\src\HddList.App\HddList.App.csproj -c Release -r win-x64 --self-contained true
```

## Stocare

Baza de date este creată în:

```text
%LOCALAPPDATA%\HddList\hddlist.db
```
