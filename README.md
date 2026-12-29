<p align="center"><img src="laserpilot/zasoby/ikona.svg" width="128" alt="Ikona LaserPilot"></p>
<h1 align="center">LaserPilot</h1>

<p align="center"><a href="../../releases"><img src="zrzuty/laserpilot-reklama.jpg" width="760" alt="LaserPilot: darmowa, przyjazna alternatywa do obsługi lasera. Ruida, GRBL i inne. Windows, po polsku."></a></p>

Bezpłatny program dla Windows do projektowania, cięcia i grawerowania na laserach ze sterownikami **Ruida**, **GRBL**, **M2 Nano (K40)** i **GCC LaserPro Spirit**. Powstał z potrzeby: brakowało bezpłatnej alternatywy, która jest przyjazna w obsłudze i mówi po polsku. Czyta znaczniki druku zwykłą kamerą i przejmuje ustawienia z programów LightBurn, RDWorks i K40 Whisperer. Po polsku i angielsku.

Wersja 0.7.1, [lista zmian](ZMIANY.md), [kolejne wersje](PLANY.md). Licencja: [freeware](LICENCJA.txt).

> **Program został stworzony przy użyciu sztucznej inteligencji (AI).** Sprawdzono go na symulatorach sterowników, ale jeszcze nie na prawdziwej maszynie. Zacznij od pierwszego połączenia ([Ruida](#pierwsze-połączenie-z-maszyną-na-sterowniku-ruida), [GRBL](#obsługa-laserów-na-grbl), [M2 Nano](#m2-nano), [GCC](#obsługa-lasera-gcc-laserpro-spirit)) i próby na odpadzie.

**In English:** LaserPilot is a free Windows program for lasers with Ruida, GRBL, M2 Nano (K40) and GCC LaserPro Spirit controllers: design tools, cutting and engraving, camera registration marks and settings import from LightBurn, RDWorks and K40 Whisperer. The interface is available in English (*Edycja → Ustawienia programu*). It was created with the help of AI and has been tested on controller simulators only, so start with scrap material and low power.

![Okno programu](zrzuty/okno.png)

![Podgląd pracy lasera z czasem](zrzuty/podglad.png)

## Uruchomienie

1. Pobierz `LaserPilot-0.7.1-windows.zip` ze strony [Releases](../../releases) i rozpakuj cały folder.
2. Uruchom `LaserPilot.exe`. Niczego nie trzeba instalować. Plik exe musi zostać w swoim folderze, a na pulpicie umieść skrót do niego.

Plik nie ma podpisu cyfrowego, więc Windows może przy pierwszym uruchomieniu pokazać ostrzeżenie SmartScreen.

Profil maszyny (rozmiar stołu, położenie zera, rodzaj połączenia) jest przejmowany z LightBurna, jeśli był zainstalowany. Zmienisz go w **Laser → Urządzenia**. Profil **Symulator** pozwala wypróbować wszystko bez maszyny.

## Funkcje

### Projektowanie
- Linie, prostokąty, elipsy, wielokąty, gwiazdy i tekst z czcionek systemowych, także wygięty po łuku.
- Edycja węzłów, miarka, przyciąganie do siatki i obiektów, wymiary i położenie wpisywane liczbami.
- Suma, różnica, część wspólna i spawanie kształtów, offset, zaokrąglanie narożników.
- Szyk prostokątny i kołowy, kopie wzdłuż ścieżki, wyrównywanie, równe rozkładanie, odbicia i obroty.
- Układanie kształtów na stole, grupowanie, blokowanie, kolejność.
- Porządkowanie rysunku: łączenie końców, domykanie ścieżek, usuwanie duplikatów, szukanie otwartych kształtów.
- Kody QR, numeracja seryjna, data i pola z pliku CSV.
- Cofanie zmian, automatyczna kopia projektu co 90 sekund i odzyskiwanie po awarii.

### Pliki
- **Import:** SVG, DXF, PDF, AI, projekty LightBurna (`.lbrn`, `.lbrn2`), pliki Ruidy (`.rd`) oraz obrazy PNG, JPG, BMP, GIF, TIFF i WebP.
- **Eksport:** SVG, DXF, plik `.rd` na pendrive, G-code dla GRBL, plik `.egv` dla M2 Nano, plik `.prn` dla GCC.
- **Ustawienia z LightBurna, RDWorks i K40 Whisperer:** materiały, warstwy, maszyny ([opis](#przeniesienie-ustawień-z-innego-programu)).

### Cięcie i grawerowanie
- 30 warstw w kolorach i 2 pomocnicze. Każda może mieć kilka podwarstw o różnych ustawieniach.
- Tryby: linia, wypełnienie, wypełnienie offsetem i obraz.
- **Linia:** kompensacja szczeliny, perforacja, wejście i wyjście, zakładka, opóźnienie włączenia i wyłączenia.
- **Mostki:** stała liczba, co podaną odległość albo ustawione ręcznie na rysunku. Początek cięcia wybiera program lub przeciągasz go po konturze ([opis](#mostki-i-początek-cięcia)).
- **Stożek do pieczątek:** pochyłe ścianki liter, moc rośnie od krawędzi wzoru ([opis](#pieczątki-ze-stożkiem)).
- **Oś Z w trakcie pracy:** ostrość niżej na wybranej warstwie i z każdym przejściem ([opis](#oś-z-w-trakcie-pracy)).
- **Wypełnienie:** odstęp linii, kąt i jego zmiana co przejście, kreskowanie krzyżowe, praca w jedną lub dwie strony, korekta przesunięcia przy skanowaniu.
- **Obraz:** 11 metod: próg, Atkinson, Floyd-Steinberg, Jarvis, Stucki, Sierra, Bayer, raster, gazetowy, szum i skala szarości ze zmienną mocą.
- Dopasowanie obrazu (jasność, kontrast, gamma), trasowanie na krzywe, przycinanie kształtem.
- Biblioteka materiałów, test materiału i test odstępu linii.
- Domyślne ustawienia warstw dla nowych projektów.
- Podgląd ruchu głowicy z szacowanym czasem pracy.
- Ciasne układanie części według obrysu, z obracaniem, na całym stole albo wewnątrz kształtu, np. resztki materiału ([opis](#układanie-części-na-materiale)).
- Optymalizacja: najpierw kształty wewnętrzne, krótkie przejazdy, najlepszy punkt startu, usuwanie nakładających się linii, priorytet warstw.

### Sterowanie maszyną Ruida
- Połączenie przez USB, Ethernet lub TCP. Start, pauza, STOP i postęp.
- Pozycja głowicy stale widoczna dużymi cyframi na dole okna, także przy ruchu z panelu maszyny.
- Od 1 do 4 laserów, każdy z własną mocą na warstwie.
- Ramka prostokątna i po obrysie, ruch ręczny osiami X, Y i Z, zapamiętane pozycje, podjazd do wskazanego punktu.
- Start od współrzędnych bezwzględnych, bieżącej pozycji albo początku użytkownika.
- Pliki w pamięci sterownika, odczyt i zapis parametrów z kopią zapasową, obrotnica (uchwyt i rolki).

### Lasery na sterownikach GRBL
- GRBL 1.1 i zgodne (grblHAL, FluidNC), przez USB albo sieć Wi-Fi.
- Start, pauza, STOP, postęp i pozycja głowicy, ramka, ruch ręczny, bazowanie i odblokowanie po alarmie.
- Moc dopasowana do prędkości (M4) albo stała (M3), osobno dla każdej warstwy. Skala szarości ze zmienną mocą.
- Odczyt i zapis ustawień sterownika (`$$`) z kopią zapasową, polecenia tekstowe w konsoli, zapis pliku G-code.
- Kamera na głowicy, znaczniki druku, obrotnica i „Drukuj i tnij” działają tak samo jak przy Ruidzie.

### Lasery K40 z płytką M2 Nano
- M2 Nano, M3 Nano i starsze płytki Lihuiyu, czyli te, z którymi działa K40 Whisperer ([opis](#m2-nano)).
- Start, pauza, STOP, postęp i pozycja głowicy, ramka, ruch ręczny, bazowanie i zwalnianie silników.
- Moc z pokrętła na maszynie albo osobna dla każdej warstwy, przez impulsy lasera. Zapis pliku EGV.
- Kamera na głowicy, znaczniki druku i „Drukuj i tnij” działają tak samo jak przy Ruidzie.

### Kamera
- Odczyt wydrukowanych kół, pierścieni, krzyży i kwadratów kamerą USB na głowicy i dopasowanie do nich linii cięcia, także gdy arkusz leży krzywo albo wydruk jest zniekształcony.
- Automatyczna kalibracja, pomiar lub ręczne wpisanie offsetu plamki, ręczna korekta linii cięcia.
- Wstawianie znaczników i PDF do druku w skali 1:1, praca na kolejnych arkuszach.
- Skan stołu kamerą i obrysowanie konturów wydruku bez znaczników.
- Kamera nad stołem jako podkład do rozmieszczania projektu, także z obiektywem szerokokątnym ([opis](#kamera-nad-stołem-z-obiektywem-szerokokątnym)).
- „Drukuj i tnij” bez kamery, z dwoma znacznikami wskazanymi głowicą.
- [Uchwyt kamery do druku 3D](uchwyt-kamery/README.md) na tubusy 16–40 mm, pliki STL i STEP.

### Laser GCC LaserPro Spirit
- Wysyłanie zadań przez drukarkę Windows, port LPT albo do pliku.
- Moc, prędkość w procentach, PPI i nadmuch osobno dla każdej warstwy.

### Wygoda
- Instalacja sterownika Windows dla każdego obsługiwanego lasera, prosto z programu ([opis](#sterownik-lasera-w-windows)).
- Jasny i ciemny motyw, skróty klawiszowe (`F1`), symulatory wszystkich czterech rodzajów sterowników.
- Interfejs po polsku i angielsku. Każdy może dodać swój język bez programowania.

## Przeniesienie ustawień z innego programu

**Plik → Importuj ustawienia z innego programu** pokazuje, co LightBurn, RDWorks i K40 Whisperer zapisały na tym komputerze. Zaznacz, co przenieść, i kliknij **Importuj**. Pliki tych programów są tylko odczytywane.

Z innego komputera przenieś plik i kliknij **Dodaj pliki** (albo przeciągnij go na okno programu):

| Plik | Co zawiera |
|---|---|
| `.clb` | biblioteka materiałów, zapisywana z okna biblioteki w LightBurnie |
| `.lbzip` | pakiet z bibliotekami, maszynami i ustawieniami (nowsze wersje LightBurna) |
| `.lbrn`, `.lbrn2` | projekt: jego warstwy trafią do biblioteki materiałów |
| `.lbprefs`, `prefs.ini`, `.lbdev` | ustawienia warstw, maszyny i ustawienia programu |
| `Param.lib` | biblioteka parametrów RDWorks, w folderze programu, np. `C:\RDWorksV8` |
| `.rld` | projekt RDWorks: ustawienia jego warstw trafią do biblioteki materiałów, rysunek nie jest wczytywany |
| `k40_whisperer.txt` | ustawienia K40 Whisperer: prędkości, przejścia, odstęp linii i maszyna; plik leży w Twoim folderze użytkownika |
| `.lbset` | parametry sterownika Ruida; wczytasz je w **Laser → Parametry sterownika → Wczytaj kopię** |

- Pozycja z uwagą „zastąpi Twoje ustawienie” ma w bibliotece tę samą nazwę, ale inne wartości. Poprzednia biblioteka zostaje w pliku `materialy-przed-importem.json`.
- Biblioteka jest wspólna dla wszystkich maszyn, a ustawienia z Ruidy nie pasują do GCC ani do lasera diodowego. Wpisz dopisek, np. „Ruida”, i trafi on do nazw materiałów.
- Kolumna **Uwagi** mówi, czego nie da się przenieść, np. trybu punktowego albo ręcznie ustawionych mostków.
- Przesunięcie i zmiana Z co przejście są przenoszone. LightBurn może liczyć kierunek osi Z odwrotnie, dlatego sprawdź znak przed pierwszym zadaniem.
- **RDWorks:** kompensacja szczeliny, ruch osi Z i tryb punktowy są tylko opisane w uwagach, wpisz je ręcznie. Biblioteki i projekty z wydania 8.01.24 sprawdzono na prawdziwych plikach, a układ nowszych projektów `.rld` tylko na przykładach. Gdy program nie rozpozna projektu, użyj pliku `Param.lib`.
- **K40 Whisperer** nie zna mocy, bo na M2 Nano ustawia się ją na maszynie. Program wpisuje 20 %, popraw to, jeśli użyjesz tych ustawień na innym laserze.
- Nie są przenoszone: kalibracja kamery, makra, skróty klawiszowe i biblioteki grafik.
- Po imporcie zrób próbę na odpadzie. Odczytu pakietów `.lbzip`, plików `.lbdev` i tabeli korekty skanu nie sprawdzono na prawdziwych plikach, bo ich format nie jest opisany.

## Pierwsze połączenie z maszyną na sterowniku Ruida

Program sprawdzono tylko z symulatorem sterownika. Zanim wytniesz cokolwiek:

1. Zamknij LightBurna i RDWorks. Port COM i port sieciowy może zajmować tylko jeden program.
2. Kliknij **Połącz**. To tylko odczyt: nic się nie rusza. Sprawdź, czy model, rozmiar stołu i pozycja głowicy się zgadzają.
3. Zdejmij materiał, wyłącz laser przełącznikiem na maszynie i stój przy wyłączniku awaryjnym.
4. Panel **Ruch**: krok 10 mm, prędkość 50 mm/s. Sprawdź, czy strzałki poruszają głowicą w dobrą stronę.
5. Narysuj mały prostokąt na środku stołu i kliknij **Ramka**.
6. Kliknij **Start** przy nadal wyłączonym laserze i obserwuj ruch.
7. Dopiero potem włącz laser i wytnij próbkę na odpadzie z małą mocą.

Przed zmianą parametrów sterownika zrób ich kopię: **Laser → Parametry sterownika → Zapisz kopię**.

**STOP**: czerwony przycisk albo `Ctrl+Pauza` w dowolnym oknie programu. Nie zastępuje wyłącznika awaryjnego na maszynie.

## Oś Z w trakcie pracy

Wystarczy stół albo głowica na zwykłym silniku krokowym, podłączonym do osi Z sterownika. Serwo ani czytnik pozycji nie są potrzebne. Działa na Ruidzie i GRBL.

1. W **Laser → Urządzenia → Maszyna** zaznacz **Oś Z** i wybierz, czy porusza stołem, czy głowicą.
2. W panelu **Ruch** naciśnij **Z+** z małym krokiem. Stół lub głowica mają ruszyć **w górę**. Jeśli ruszają w dół, zaznacz **odwróć kierunek Z**.
3. Ustaw **Limit ruchu Z w zadaniu** tak, żeby głowica nie mogła w nic uderzyć. Zadanie, które chce przesunąć oś dalej, nie zostanie uruchomione.
4. Ustaw ostrość na powierzchni materiału.
5. W ustawieniach warstwy wpisz **Przesunięcie Z** (o ile niżej ma być ostrość) albo **Zmiana Z co przejście**. Przykład: sklejka 9 mm w 3 przejściach, zmiana 3 mm.

Laser gaśnie na czas ruchu osi, a po zadaniu oś wraca na wysokość startową. Po STOP może zostać na innej wysokości i program o tym przypomni.

**Nie sprawdzono tego jeszcze na prawdziwej maszynie.** Pierwszą próbę zrób z wyłączonym laserem, bez materiału i z małym przesunięciem, np. 1 mm. Po autofokusie niektóre sterowniki mogą nie pozwolić zjechać poniżej zera osi Z.

### Grawer i cięcie na różnych wysokościach w jednym zadaniu

1. Grawer narysuj na jednej warstwie, a cięcie na drugiej. Warstwa graweru ma być na liście wyżej, wtedy wykona się pierwsza.
2. Ustaw ostrość na materiale, tak jak do cięcia. To jest wysokość startowa zadania.
3. W warstwie graweru wpisz **Przesunięcie Z** z minusem, np. `-3 mm`: ostrość będzie 3 mm nad materiałem. W warstwie cięcia zostaw 0.

## Pieczątki ze stożkiem

Stożek działa na Ruidzie i GRBL, w trybie **Wypełnienie**, przy kącie skanowania 0° albo 90°.

1. Narysuj wzór pieczątki i wokół niego ramkę, oba na tej samej warstwie. Program wybierze gumę między ramką a literami.
2. Odbij całość w poziomie, bo pieczątka musi być lustrzana.
3. W ustawieniach warstwy wpisz **Stożek (pieczątki)**, np. 0,8 mm. Na tym odcinku od liter moc rośnie z **min.** do **maks.**, więc ścianki są pochyłe. Moc min. ustaw tuż powyżej progu zapłonu rury, zwykle 10-12 %.
4. Obrys pieczątki wytnij osobną warstwą.

Sprawdzone na symulatorze, jeszcze nie na prawdziwej maszynie.

## Mostki i początek cięcia

Narzędzie **Mostki i początek cięcia** jest na lewym pasku (`Ctrl+M`).

![Mostki i początek cięcia na rysunku](zrzuty/mostki.png)

- Kliknij linię, aby dodać mostek. Przeciągnij go, aby przesunąć, a kliknij, aby usunąć.
- **Rozłóż równo** ustawia podaną liczbę mostków na każdym konturze zaznaczenia, a potem możesz je poprawić.
- Zielona strzałka pokazuje początek i kierunek cięcia. Przeciągnij ją w wybrane miejsce, dwuklik przywraca wybór programu.
- Szerokość mostka ustawiasz w warstwie. Kontur z ręcznymi mostkami nie dostaje automatycznych.

Mostki przesuwają się, obracają i kopiują razem z kształtem i zapisują się w projekcie.

## Układanie części na materiale

**Rozmieść → Ułóż ciasno na stole** układa zaznaczone kształty, a bez zaznaczenia wszystkie.

- Otwory i napisy przesuwają się razem ze swoją częścią. Zablokowane kształty zostają na miejscu i są omijane.
- Obracanie **co 180°** zachowuje kierunek słojów, **co 90°** i mniej daje zwykle ciaśniejszy układ.
- Żeby ułożyć części na resztce materiału, narysuj jej obrys, zaznacz części, a obrys na końcu, i wybierz **wewnątrz ostatnio zaznaczonego kształtu**.
- Części, które się nie zmieściły, leżą obok stołu i są zaznaczone.

## Kamera nad stołem z obiektywem szerokokątnym

Korekcja jest potrzebna tylko wtedy, gdy proste krawędzie stołu wychodzą na obrazie wygięte.

1. **Laser → Kamera nad stołem → Plansza do druku**. Wydrukuj szachownicę w dowolnej skali i przyklej na płaską, sztywną płytę.
2. Włącz kamerę i kliknij **Zbieraj zdjęcia planszy**. Kładź planszę w różnych miejscach, także przy brzegach i w rogach obrazu, i za każdym razem poczekaj na dźwięk.
3. Po kilkunastu zdjęciach program sam policzy korekcję. Możesz też kliknąć **Oblicz korekcję** wcześniej, od 6 zdjęć.
4. Kliknij **Kalibruj** i wskaż cztery znaczniki na stole.

Obraz jest dokładny na wysokości, na której leżały znaczniki. Przy grubym materiale połóż je na jego powierzchni. Korekcję sprawdzono na sztucznych zdjęciach, jeszcze nie na prawdziwej kamerze.

## Obsługa laserów na GRBL

Obsługę GRBL sprawdzono tylko z symulatorem, który powstał razem z programem na podstawie oficjalnego opisu GRBL 1.1. Zadanie płynie z komputera przez cały czas pracy, więc nie zamykaj programu, nie odłączaj kabla i nie usypiaj komputera.

**Podłączenie:**

1. Zamknij inne programy, które używają lasera (LightBurn, LaserGRBL).
2. **Laser → Urządzenia → Dodaj → GRBL**. Wybierz port COM albo adres IP płytki. Prędkość łącza to zwykle 115200, a port sieciowy 23.
3. Wpisz rozmiar pola i sprawdź położenie zera. W większości laserów GRBL jest ono z przodu po lewej.
4. Kliknij **Połącz**. Głowica się nie ruszy. Program odczyta zakres mocy (`$30`), prędkości i przyspieszenia, a gdy tryb lasera (`$32`) jest wyłączony, zapyta, czy go włączyć.

**Pierwsza próba:**

1. Załóż okulary dobrane do lasera i połóż odpad. Trzymaj rękę przy wyłączniku zasilania.
2. Maszyna z krańcówkami: panel **Ruch**, przycisk bazowania. Jeśli program zapyta o współrzędne maszyny, przyjmij je. Maszyna bez krańcówek: przed włączeniem ustaw głowicę ręką w przednim lewym rogu (połączenie z programem też zeruje pozycję) albo pracuj z **Zacznij od: Bieżąca pozycja**.
3. Sprawdź strzałkami kierunki ruchu.
4. Narysuj mały prostokąt, kliknij **Ramka**, a potem **Start** z małą mocą.

**Gdy coś się zatrzyma:** po alarmie maszyna jest zablokowana. Zbazuj ją ponownie albo, jeśli nie ma krańcówek, kliknij **Odblokuj** w panelu Ruch. Po STOP pozycja zostaje zachowana.

**Grawerowanie zdjęć:** szybkie obrazy mogą wymagać więcej danych, niż przeniesie kabel. Program ostrzega o tym przed startem. Pomaga mniejsza prędkość albo większy odstęp linii.

**Czego nie ma dla GRBL:** plików w pamięci sterownika i kart SD, drugiego lasera, autofokusu oraz sterowników starszych niż GRBL 1.1.

## Sterownik lasera w Windows

Jeśli laser działał już na tym komputerze z innym programem, zwykle niczego nie trzeba instalować. Na nowym komputerze:

1. Podłącz laser kablem USB i włącz go.
2. Dodaj go w **Laser → Urządzenia**, a potem wybierz **Laser → Zainstaluj sterownik lasera**. Program pokaże, czego ten laser potrzebuje i czy Windows już to ma.
3. Kliknij **Zainstaluj** i potwierdź pytanie Windows o zgodę administratora.

| Laser | Sterownik | Skąd się bierze |
|---|---|---|
| Ruida przez USB | FTDI | program pobiera go z serwera Microsoftu (1,1 MB) |
| GRBL | CH340 / CH341 | jest w folderze programu |
| GRBL, część płytek | CP210x albo FTDI | program pobiera go z serwera Microsoftu |
| GRBL na Arduino Uno, STM32, ESP32-S3, RP2040 | zwykle żaden | ma go Windows |
| M2 Nano i pozostałe płytki K40 | CH341 (EPP) | jest w folderze programu |
| GCC LaserPro Spirit | drukarka Generic / Text Only | ma ją Windows, program ją dodaje |
| dowolny przez sieć | żaden | |

Sterownika FTDI nie ma w paczce, bo nie pozwala na to jego licencja, a dla CP210x nie potwierdziliśmy zgody producenta. Program odkłada pobrane sterowniki w swoim folderze `sterowniki`. Możesz więc skopiować cały folder programu na komputer bez internetu.

Wszystkie te sterowniki mają podpis Microsoftu. Instalacji nie sprawdzono jeszcze z podłączonym laserem.

## M2 Nano

Dotyczy laserów K40 i podobnych z płytką Lihuiyu (Lhystudios). Nazwa jest nadrukowana na płytce, np. `6C6879-LASER-M2`. Obsługę sprawdzono tylko z symulatorem, który powstał razem z programem, a zadania porównano z odczytem programu MeerK40t. Zadanie płynie z komputera przez cały czas pracy, więc nie zamykaj programu, nie odłączaj kabla i nie usypiaj komputera.

| Płytka | Co wybrać |
|---|---|
| LASER-M2, HT Master5, HT Master6, HT-XEON5, HT-XEON-DRV | M2 Nano |
| LASER-M3 | M3 Nano |
| LASER-M1, LASER-M, LASER-B1, LASER-B2, LASER-B, LASER-A | tę samą nazwę |

Płytki Moshi, Cohesion3D i Smoothieware mówią innym językiem i nie będą działać.

**Sterownik USB:** jeśli laser działał już na tym komputerze z LaserDRW, CorelLaser albo K40 Whisperer, niczego nie instaluj. Na nowym komputerze:

1. Podłącz laser kablem i włącz go.
2. **Laser → Zainstaluj sterownik lasera → Zainstaluj** ([opis](#sterownik-lasera-w-windows)). Klucz USB od LaserDRW nie jest potrzebny.

Jeśli chcesz używać też K40 Whisperer, zainstaluj zamiast tego sterownik z [jego instalatora](https://www.scorchworks.com/K40whisperer/k40w_setup.html). LaserPilot działa z oboma, a K40 Whisperer tylko ze swoim.

**Podłączenie:**

1. Zamknij inne programy, które używają lasera.
2. **Laser → Urządzenia → Dodaj → M2 Nano**. Wybierz płytkę i wpisz rozmiar pola. Zero jest w K40 z tyłu po lewej, tam głowica jedzie po włączeniu. Jeśli jedzie w prawo, zmień **Zero maszyny** na tył, prawa strona.
3. Kliknij **Połącz**. Głowica się nie ruszy.

**Pierwsza próba:**

1. Włącz chłodzenie wodą i wyciąg, zamknij pokrywę, połóż odpad. Trzymaj rękę przy wyłączniku zasilania.
2. W panelu **Ruch** naciśnij przycisk z domkiem. Płytka nie podaje swojej pozycji, więc program liczy ją od tego miejsca.
3. Sprawdź strzałkami kierunki ruchu.
4. Ustaw małą moc na maszynie, narysuj kwadrat 50 × 50 mm, kliknij **Ramka**, a potem **Start**.
5. Zmierz kwadrat. Jeśli wymiar się nie zgadza, wpisz korektę w **Urządzenia → Maszyna**.

**Moc:** ustawiasz ją pokrętłem lub przyciskami na maszynie, a moc w warstwach niczego nie zmienia. Jeśli wybierzesz **z programu, impulsami lasera**, program będzie włączał i gasił laser wiele razy na milimetr. Działa wtedy moc każdej warstwy, skala szarości i stożek, a na maszynie ustawiasz największą moc. M3 Nano potrafi też przyjąć moc z programu.

**Po STOP** w trakcie ruchu program nie wie, gdzie stoi głowica, i poprosi o bazowanie.

**Zadanie bez bazowania:** kliknij **Zwolnij silniki**, ustaw głowicę ręką i wybierz **Zacznij od: Bieżąca pozycja**.

**Kontury przesunięte po dłuższych przejazdach:** w **Urządzenia → Maszyna** wyłącz szybkie przejazdy.

**Czego nie ma dla M2 Nano:** osi Z i nadmuchu sterowanych z programu, drugiego lasera, plików w pamięci i parametrów sterownika. Cięcie jest możliwe do 240 mm/s, a grawerowanie do 500 mm/s, ale słabsze silniki mogą gubić kroki już wcześniej. Program ostrzega, gdy cięcie jest szybsze niż 140 mm/s.

**Plik EGV** otworzysz w LaserDRW, K40 Whisperer i MeerK40t. Zadanie zaczyna się w zerze maszyny, więc najpierw ją zbazuj.

## Obsługa lasera GCC LaserPro Spirit

Dla Windows laser GCC jest drukarką. Program wysyła zadanie do pamięci maszyny i na tym jego rola się kończy: maszyna niczego nie odsyła. **Uruchamiasz, wstrzymujesz i zatrzymujesz ją tylko klawiszami na jej panelu.** STOP w programie przerywa jedynie wysyłanie.

**Podłączenie:**

1. Podłącz laser kablem USB albo LPT. Jeśli działa z nim oryginalny sterownik GCC, użyj tej samej drukarki. Jeśli nie, wybierz **Laser → Zainstaluj sterownik lasera**, wskaż port lasera (np. USB001 albo LPT1) i kliknij **Dodaj drukarkę**.
2. W programie: **Laser → Urządzenia → Dodaj → GCC LaserPro Spirit**. Wybierz drukarkę lasera. Nie wybieraj zwykłej drukarki, bo zadrukuje stos kartek.
3. Na panelu maszyny ustaw *Set Command Mode* na **Default**.

**Pierwsza próba** (formatu zadań nie sprawdzono jeszcze na prawdziwej maszynie):

1. Połóż odpad i ustaw ostrość. Klawiszami na panelu ustaw głowicę na środku stołu.
2. Narysuj prostokąt 40 × 30 mm. Ustaw prędkość 5 %, moc 5 %, a w panelu **Laser** wybierz **Zacznij od: Bieżąca pozycja**.
3. Kliknij **Połącz**, potem **Ramka**. Na maszynie pojawi się zadanie RAMKA. Uruchom je klawiszem **Start/Stop**: głowica powinna objechać prostokąt bez wypalania.
4. Kliknij **Wyślij** i uruchom zadanie na panelu. Trzymaj rękę na klawiszu **Start/Stop**.
5. Zmierz wynik. Dopiero potem spróbuj „Współrzędne bezwzględne”. Jeśli wzór wyjdzie przesunięty w bok, popraw **Przesunięcie zera X** w ustawieniach urządzenia.

**Ustawienia warstw:** prędkość jest w procentach maksymalnej (Spirit: 1524 mm/s), tak jak w sterowniku GCC. PPI to liczba impulsów lasera na cal. Jedno zadanie może mieć do 16 różnych zestawów prędkości, mocy, PPI i nadmuchu.

**Wypełnienia i obrazy** program wykonuje liniami wektorowymi, bo ten format jest potwierdzony zapisem z oryginalnego sterownika. Jest to wolniejsze niż raster. Raster włączysz w **Urządzenia → Maszyna → Grawerowanie**, na własne ryzyko.

**Czego nie ma dla GCC:** ruchu głowicą z programu, odczytu znaczników kamerą na głowicy, obrotnicy, skali szarości ze zmienną mocą, plików i parametrów maszyny. Inne lasery GCC (np. Mercury) mówią innym językiem i nie będą działać.

**Plik PRN:** zapisane zadanie można wysłać bez programu poleceniem `copy /b plik.prn \\.\LPT1`.

## Cięcie wydruków ze znacznikami

Kamera na głowicy odczytuje wydrukowane znaczniki, np. czarne koła 6 mm, a program dopasowuje do nich linię cięcia. Wystarczy zwykła kamera USB i sterownik Ruida albo GRBL. Maszyny GRBL bez bazowania nie wyłączaj ani nie rozłączaj między odczytem znaczników a cięciem.

**Raz, po zamocowaniu kamery** (uchwyt do druku 3D: [uchwyt-kamery](uchwyt-kamery/README.md)):

1. Połącz się z maszyną i otwórz **Laser → Znaczniki druku** (`Alt+K`). Włącz kamerę i ustaw ostrość na materiał.
2. Zakładka **Kamera i offset**: połóż pod kamerą wydrukowany znacznik i kliknij **Kalibruj kamerę**. Głowica zrobi kilka małych ruchów z wyłączonym laserem.
3. Offset plamki wpisz ręcznie albo zmierz: **Wypal kółko** na skrawku papieru, najedź na nie kamerą i kliknij **Zmierz offset**.

**Przy każdym projekcie:**

1. Zakładka **Znaczniki**: **Wstaw nowe** dodaje cztery znaczniki, a **Znajdź** wyszukuje te, które już są w projekcie.
2. **PDF do druku** zapisuje arkusz w skali 1:1. Drukuj w skali 100%, bez dopasowania do strony.
3. Połóż arkusz na stole, najedź kamerą nad znacznik 1 i kliknij **Odczytaj znaczniki**.
4. Uruchom **Podgląd**, a potem **Start**. Przy następnym arkuszu kliknij **Następny arkusz**.

Jeśli linia omija druk zawsze o tyle samo, wpisz różnicę w polu **Korekta linii cięcia**. Po zmianie wysokości kamery powtórz kalibrację i pomiar offsetu.

Bez maszyny możesz to przećwiczyć w profilu **Symulator**: wybierz „Kamera symulowana” i kliknij **Połóż wirtualny wydruk**.

## Tłumaczenie na inne języki

**Edycja → Ustawienia programu → Pliki tłumaczeń** tworzy plik nowego języka, np. `de.po`, i otwiera folder, w którym leży. Uzupełnij go w Notatniku albo w darmowym programie Poedit. Przy każdym tekście jest wersja angielska. Po ponownym uruchomieniu wybierz język w ustawieniach. Brakujące wpisy pokażą się po angielsku.

Szablon to [jezyki/laserpilot.pot](jezyki/laserpilot.pot), a kompletny przykład to [jezyki/en.po](jezyki/en.po).

## Sterowniki i połączenia

| Sterownik | Połączenie | Uwagi |
|---|---|---|
| Ruida | USB | układ FTDI widoczny jako port COM |
| Ruida | Ethernet (UDP) | wszystkie modele z gniazdem sieciowym; komputer i sterownik w tej samej sieci |
| Ruida | TCP | RDC8445S i moduły Wi-Fi |
| Ruida | plik `.rd` | zapis na pendrive |
| GRBL 1.1 i zgodne | USB | port COM płytki, zwykle 115200 b/s |
| GRBL 1.1 i zgodne | TCP | płytki z Wi-Fi, zwykle port 23 |
| GRBL 1.1 i zgodne | plik `.gcode` | do uruchomienia z karty albo innego programu |
| M2 Nano, M3 Nano i starsze Lihuiyu | USB | sterownik CH341 albo libusb ([opis](#m2-nano)) |
| M2 Nano, M3 Nano i starsze Lihuiyu | plik `.egv` | do uruchomienia z innego programu |
| GCC LaserPro Spirit | drukarka Windows, LPT, plik `.prn` | pracę uruchamia się na panelu maszyny |

Dla Ruidy obsługiwane są trzy znane warianty kodowania (644x / 844x / 6332, 634XG i 0x38). Po sieci wariant wykrywa się sam, przy USB decyduje wybrany model.

## Czego brakuje względem LightBurna

- sterowników innych niż Ruida, GRBL, M2 Nano i GCC LaserPro Spirit,
- importu ręcznie ustawionych mostków z projektów LightBurna.

Zmiana osi Z w trakcie zadania oraz lasery 3 i 4 działają na symulatorze, ale nie sprawdzono ich jeszcze na maszynie.

Względem sterownika wizyjnego RDV6445G brakuje rozpoznawania dowolnego wzoru zamiast znacznika oraz arkuszy, na których każdy element ma własne znaczniki.

## Kolejne wersje

Plan rozwoju: [PLANY.md](PLANY.md).

## Licencja

Program jest bezpłatny także w firmie: [LICENCJA.txt](LICENCJA.txt). Kod źródłowy jest udostępniony do wglądu na tych samych zasadach, to nie jest licencja open source. Biblioteki innych autorów: [LICENCJE-BIBLIOTEK.txt](LICENCJE-BIBLIOTEK.txt).

## Dla programisty

Uruchomienie ze źródeł (Python 3.11 lub nowszy):

```
py -3 -m venv .venv
.venv\Scripts\python -m pip install -r requirements-dev.txt
.venv\Scripts\python -m laserpilot
```

- `laserpilot/ruida` protokół, transport, pliki `.rd`, symulator
- `laserpilot/grbl` G-code, połączenie, ustawienia i symulator GRBL
- `laserpilot/lihuiyu` zadania, połączenie USB i symulator M2 Nano
- `laserpilot/gcc` zadania GCC Spirit, wysyłanie, dekoder i symulator
- `laserpilot/drivers.py` wybór generatora według rodzaju sterownika
- `laserpilot/core` geometria, model projektu, generator ścieżek
- `laserpilot/formats` import i eksport
- `laserpilot/ui` interfejs
- `laserpilot/i18n.py` tłumaczenia; po zmianie tekstów uruchom `python -m laserpilot.i18n`
- `laserpilot/zasoby/ikona.svg` ikona programu
- `zbuduj_exe.py` buduje `LaserPilot.exe` (`.venv\Scripts\python zbuduj_exe.py`)
- `uchwyt-kamery/uchwyt.py` model parametryczny uchwytu (CadQuery)

Testy: `.venv\Scripts\python -m pytest`. Testy oznaczone `sim` zajmują porty 50200 i 50207, więc nie uruchamiaj ich równolegle ani przy podłączonym symulatorze.

Ustawienia, biblioteka materiałów i dziennik błędów leżą w `%USERPROFILE%\.laserpilot`.

Źródła opisów protokołów Ruida, GRBL, Lihuiyu i GCC: [LICENCJE-BIBLIOTEK.txt](LICENCJE-BIBLIOTEK.txt).
