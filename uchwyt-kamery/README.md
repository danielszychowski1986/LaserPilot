# Uchwyt kamery na głowicę lasera CO2

Obejma zaciska się na tubusie soczewki, a kamera patrzy pionowo w dół obok dyszy.
Projekt sprawdzono tylko w modelu 3D. Nie został jeszcze wydrukowany ani przymierzony.

![Podgląd](podglad.png)

## Co wydrukować

| Plik w folderze STL | Sztuk | Uwagi |
|---|---|---|
| `obejma-przod-XXmm` i `obejma-tyl-XXmm` | po 1 | XX = średnica tubusu |
| `wspornik` | 1 | regulacja wysokości, 28 mm |
| `plyta` | 1 | regulacja odległości od dyszy, 14 mm |
| `oslona` | 1 | niekonieczna, chroni obiektyw przed dymem |

**Najpierw zmierz suwmiarką średnicę tubusu** w miejscu, gdzie ma siedzieć obejma. W chińskich głowicach
to najczęściej 24 mm (seria C) albo 25 mm (seria E). Gotowe są też 16, 20, 22, 28, 30, 35 i 40 mm.
Inną średnicę wygeneruje `python uchwyt.py 26.5` (wymaga `pip install cadquery`). W folderze STEP są
pliki do edycji w programie CAD.

**Druk:** PETG, ASA lub ABS (nie PLA, bo z czasem luzuje się pod śrubami), warstwa 0,2 mm, 4 obrysy,
wypełnienie 40%, bez podpór. Pliki są już ustawione tak, jak mają leżeć na stole drukarki.

**Śruby:** 2 × M4×20 (zacisk), 4 × M4×16, 6 nakrętek M4, 8 podkładek M4. Do osłony lub modułu USB
4 × M2×12 z nakrętkami.

## Montaż

1. Wyłącz maszynę. Wsuń dwie nakrętki od góry w przednią połówkę obejmy i dwie w gniazda po bokach.
2. Zaciśnij obejmę na tubusie nad pierścieniem mocującym soczewkę. Dokręcaj na przemian i z wyczuciem.
3. Przykręć wspornik i płytę. **Spód osłony musi być co najmniej 10 mm wyżej niż koniec dyszy.**
4. Połóż kamerę obiektywem w okno płyty. Zwykłą kamerę przypnij opaskami lub rzepem przez cztery
   podłużne otwory. Moduły USB 32 × 32 i 38 × 38 mm pasują na śruby M2 (otwory co 28 i 34 mm).
5. Ustaw ostrość na materiał. W wielu tanich kamerach trzeba przekręcić pierścień obiektywu.
6. Przewód USB poprowadź razem z wężykiem powietrza, z zapasem na cały ruch.
7. Do osłony można wkleić szybkę z przezroczystej plexi 2 mm, koło Ø33,8 mm.

**Zanim włączysz maszynę:** przesuń głowicę ręką do wszystkich czterech rogów i sprawdź, czy uchwyt
o nic nie zahacza, zwłaszcza w rogu bazowania. Obejma ma być skręcona tak, żeby uchwyt nie dotykał
ramy ani czujników. Można ją obrócić wokół tubusu w dowolną stronę.

## Offset

Kamera wypada 63–77 mm od wiązki (dla tubusu 24 mm; ogólnie: połowa średnicy + 51 do 65 mm). To tylko
punkt wyjścia. Dokładną wartość zmierz w programie: *Laser, Znaczniki druku, Kamera i offset*.
Tyle samo miejsca przy jednej krawędzi stołu pozostanie poza zasięgiem kamery.
