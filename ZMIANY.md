# Zmiany

## 0.7.1 (29 grudnia 2026)

Sprawdzone bez podłączonego lasera.

**Nowe**
- **Instalacja sterownika Windows prosto z programu** dla każdego obsługiwanego lasera: *Laser, Zainstaluj sterownik
  lasera*. Program pokazuje, czy sterownik już jest i czy laser jest podłączony.
- Sterowniki CH340/CH341 (GRBL) i CH341 (M2 Nano) są w folderze programu. FTDI (Ruida) i CP210x program pobiera z serwera
  Microsoftu.
- Dla lasera GCC Spirit program sam dodaje drukarkę na wybranym porcie.
- Gdy laser nie zostanie znaleziony na USB, program podpowiada instalację sterownika.

## 0.7.0 (29 grudnia 2026)

Sprawdzone na symulatorach, jeszcze nie na prawdziwej maszynie.

**Nowe**
- **Lasery K40 i podobne z płytką M2 Nano**, a także M3 Nano, M1, M, B1, B2, B i A, czyli wszystkie, z którymi działa
  K40 Whisperer. *Laser, Urządzenia, Dodaj, M2 Nano*.
- Start, pauza, STOP, ramka, ruch ręczny, bazowanie, zwalnianie silników, pozycja głowicy i postęp pracy.
- Mniejsza moc na warstwie, skala szarości i stożek także na M2 Nano, przez impulsy lasera.
- Zapis pliku EGV i symulator płytki do ćwiczenia bez maszyny.
- **Import ustawień z RDWorks** (biblioteka `Param.lib` i projekty `.rld`) **i z K40 Whisperer**
  (`k40_whisperer.txt`), w tym samym oknie co z LightBurna.

## 0.6.1 (27 grudnia 2026)

Sprawdzone na symulatorach, jeszcze nie na prawdziwej maszynie.

**Nowe**
- **Stożek do pieczątek** (Ruida i GRBL): w wypełnieniu moc rośnie od krawędzi wzoru, więc litery mają pochyłe ścianki.
- Import stożka (Ramp Length, Ramp Outer Edge) z LightBurna.

**Poprawione**
- Na GRBL widać moc minimalną tam, gdzie się liczy: przy skali szarości i stożku.

## 0.6.0 (23 grudnia 2026)

Sprawdzone na symulatorach i sztucznych zdjęciach, jeszcze nie na prawdziwej maszynie.

**Nowe**
- **Oś Z w trakcie zadania** (Ruida i GRBL): przesunięcie ostrości na warstwie i zmiana z każdym przejściem, limit ruchu,
  powrót na wysokość startową i ostrzeżenie po STOP.
- **Pozycja głowicy** stale widoczna dużymi cyframi na dole okna, także przy ruchu z panelu maszyny.
- **Lasery 3 i 4** na sterownikach Ruida, każdy z własną mocą na warstwie.
- **Ręczne mostki i początek cięcia**: nowe narzędzie `Ctrl+M`, przeciąganie po konturze i równe rozkładanie.
- **Układanie części według obrysu**, z obracaniem, omijaniem zablokowanych kształtów i układaniem wewnątrz kształtu.
- **Korekcja obiektywu szerokokątnego** w kamerze nad stołem, z planszą do wydrukowania.
- Import przesunięcia Z i zmiany Z co przejście z LightBurna.

**Poprawione**
- Na maszynach z dwoma laserami drugi laser nie był włączany w zadaniu, mimo że był zaznaczony w warstwie.
- Kamera nad stołem: podkład nie przesuwa się już, gdy kamera zmieni rozdzielczość po kalibracji.

## 0.5.0 (23 grudnia 2026)

**Nowe**
- **Lasery na sterownikach GRBL** (GRBL 1.1, grblHAL, FluidNC), przez USB albo sieć Wi-Fi. *Laser, Urządzenia, Dodaj,
  GRBL*. Sprawdzone na symulatorze, jeszcze nie na prawdziwej maszynie.
- Start, pauza, STOP, ramka, ruch ręczny, bazowanie, odblokowanie po alarmie, pozycja głowicy i postęp pracy.
- Moc dopasowana do prędkości (M4) albo stała (M3) dla każdej warstwy, skala szarości, nadmuch.
- Po połączeniu program sam odczytuje zakres mocy, prędkości i przyspieszenia, i sprawdza tryb lasera.
- Ustawienia sterownika GRBL z kopią zapasową, polecenia tekstowe w konsoli i zapis pliku G-code.
- Kamera ze znacznikami druku i obrotnica działają także z GRBL.
- Symulator GRBL do ćwiczenia bez maszyny.
- Import maszyn GRBL z LightBurna.

**Zmienione**
- Nowy opis w oknie *O programie*.

## 0.4.2 (23 grudnia 2026)

**Nowe**
- Program uruchamia się plikiem **`LaserPilot.exe`**, bez instalowania Pythona. Plik `uruchom.bat` nie jest już potrzebny.
- Nowa ikona programu.
- W oknie *O programie*: informacja, że program powstał przy użyciu AI, i zakładka *Kolejne wersje*.
- Pełny opis funkcji w README.

## 0.4.1 (23 grudnia 2026)

**Poprawione**
- Program nie wyłącza się już po zamknięciu okna *Importuj ustawienia z LightBurna*.

## 0.4.0 (23 grudnia 2026)

**Nowe**
- **Import ustawień z LightBurna** (*Plik, Importuj ustawienia z LightBurna*). Program sam znajduje LightBurna na
  komputerze, pokazuje listę z podglądem i przenosi zaznaczone pozycje. Pliki LightBurna pozostają bez zmian.
- Przenoszone są: biblioteki materiałów, ustawienia warstw, maszyny z korektą skanu, siatka, przyciąganie, czcionka,
  prędkość ruchu ręcznego i optymalizacja cięcia.
- Źródła: `.clb`, pakiety `.lbzip`, `.lbprefs`, `prefs.ini`, `.lbdev`, `.lbset` oraz projekty `.lbrn` i `.lbrn2`.
- Przy każdej pozycji widać, czego nie da się przenieść. To samo program mówi po otwarciu projektu LightBurna.
- Kopię parametrów Ruidy z LightBurna (`.lbset`) wczytasz w oknie *Parametry sterownika*. Program zaznaczy różnice.
- Domyślne ustawienia warstw dla nowych projektów (przycisk w *Ustawieniach cięcia*).
- Mostki co podaną odległość wzdłuż obwodu.

**Poprawione**
- Projekty i biblioteki LightBurna: czytane są też mostki, wejścia i wyjścia, zakładka, opóźnienia, stała moc,
  podwarstwy w bibliotece i ukrycie warstwy. Pominięte w pliku wartości są takie jak w LightBurnie (np. prędkość
  100 mm/s, a nie 20).
- Perforacja nie włącza się już sama po otwarciu projektu LightBurna.
- Linie i obraz w tym samym kolorze zachowują osobne ustawienia.

## 0.3.0 (23 grudnia 2026)

**Nowe**
- **Lasery GCC LaserPro Spirit** na oryginalnym sterowniku (*Laser, Urządzenia, Dodaj, GCC LaserPro Spirit*). Program
  wysyła zadanie przez drukarkę Windows albo port LPT lub zapisuje je do pliku PRN.
- Moc, prędkość w procentach, PPI i nadmuch osobno dla każdej warstwy, do 16 różnych ustawień w zadaniu.
- Start od bieżącej pozycji głowicy, ramka z wyłączonym laserem i symulator lasera GCC.
- Grawerowanie liniami. Szybsze grawerowanie rastrem jest do włączenia w ustawieniach, ale czeka na sprawdzenie na
  maszynie.

**Zmienione**
- Program wyłącza przyciski, których wybrana maszyna nie obsługuje. Dla sterowników Ruida nic się nie zmieniło.

## 0.2.0 (23 grudnia 2026)

**Nowe**
- **Znaczniki druku z kamery na głowicy** (*Laser, Znaczniki druku*, `Alt+K`). Program czyta koła, pierścienie, krzyże
  i kwadraty zwykłą kamerą USB i dopasowuje cięcie do przesuniętego, obróconego lub zniekształconego wydruku.
- Automatyczna kalibracja kamery oraz pomiar lub ręczne wpisanie offsetu kamery względem plamki lasera.
- Korekta linii cięcia w X i Y, gdy po próbie linia omija druk.
- Wstawianie znaczników wokół projektu i PDF do druku w skali 1:1.
- Praca na kolejnych arkuszach, opcjonalnie ze startem cięcia zaraz po odczycie.
- Skan stołu kamerą na głowicy i obrysowanie konturów wydruku bez znaczników.
- Projekt 3D uchwytu kamery na tubusy 16–40 mm (folder `uchwyt-kamery`).
- Interfejs po polsku i angielsku. Każdy może dodać swój język (folder `jezyki`).
- Okno *O programie* z zakładkami: licencja freeware, biblioteki, zmiany.

**Zmienione**
- Import PDF i AI działa na bibliotece PDFium. Poprzednia miała licencję, która nie pasowała do freeware.
- `uruchom.bat` sam doinstalowuje biblioteki po aktualizacji programu.

## 0.1.0

- Pierwsza wersja: projektowanie, cięcie i grawerowanie na sterownikach Ruida.
