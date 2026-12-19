# Aqara M1S Zigbee 0.37.39 · RT2.38

## Cum se recuperează o întârziere

O întârziere de o secundă la trimiterea datelor declanșează verificarea rezervei fiecărui hub. Integrarea folosește măsurătorile ceasului și, între ele, solicită periodic nivelul bufferului pe conexiunea existentă. Cererile sunt separate de trimiterea audio și se fac cel mult una simultan pe fiecare conexiune.

Din ultima rezervă confirmată se scade timpul scurs, inclusiv timpul de răspuns. Se păstrează o marjă de 500 ms. Așteptarea este limitată suplimentar de durata de audio pe care receiverul o poate stoca și de întârzierea acumulată. Dacă rămâne timp suficient pentru următoarea verificare peste o secundă, hubul continuă pe același flux. După două expirări TCP consecutive, HA poate aștepta o singură dată în plus, cel mult 1,25 secunde, pentru datele deja trimise.

O citire mai veche de patru secunde, lipsa telemetriei valide, o legătură închisă sau datele deja ieșite din istoric elimină această prelungire. O eroare de transport confirmată și o eroare ALSA confirmată păstrează recuperarea individuală. Pornirea, ceasul comun, corecția de viteză și bufferele rămân cele din 0.37.38.

## Redare în grup

Fiecare router RT2 poate stoca 143 de blocuri de câte 35 ms, în total 5.005 ms. Creșterea față de cele 96 de blocuri anterioare costă aproximativ 206 KiB RAM pe hub. Parametrii ALSA și algoritmul de corecție a ceasurilor rămân cei din 0.37.37.

Pornirea păstrează pragul de preîncărcare din HA, primele 60 de blocuri pentru Radio Browser sau 40 pentru celelalte surse și comanda comună de pornire la 300 ms. La surse scurte se folosesc blocurile disponibile.

După primele 16 perioade, integrarea poate trimite un bloc suplimentar la fiecare opt perioade, dacă există date decodate în avans. În HA se păstrează cel puțin 29 de blocuri la fiecare astfel de transfer. Trimiterea se oprește la ținta de 143 de blocuri. Redarea continuă la viteza normală. La lipsa temporară a datelor, grupul consumă mai întâi avansul acumulat. O sursă live care transmite strict în timp real poate rămâne sub țintă.

Hubul care revine preia istoricul de pe ceasul comun. După primele maximum 65 de blocuri primește comanda de pornire, apoi restul istoricului pe propria conexiune. La finalul natural, HA așteaptă confirmarea golirii, în limita a aproximativ 7 secunde. Oprirea manuală poate anula imediat acest proces.

## Diagnostic

În atributele entității de grup apar următoarele valori.

- `group_receiver` indică `rt2` când este activ noul receiver.
- `rt2_buffer_capacity_ms` indică 5005 ms.
- `rt2_buffer_ms` arată rezerva efectivă de PCM în memoria fiecărui hub, după predarea unui bloc către ALSA. De exemplu, la capacitate maximă se pot vedea 4970 ms. Măsurarea se face periodic, de regulă la aproximativ o secundă. O valoare nulă indică o probă absentă sau expirată.
- `rt2_buffer_deferrals` numără amânările pentru fiecare hub în timpul redării. Un incident poate genera mai multe amânări. Un dicționar gol indică zero amânări.
- `rt2_extra_sent_ms` arată avansul suplimentar trimis de HA.
- `group_offset_ms` arată estimarea decalajului de ceas. O valoare nulă indică lipsa unei comparații valide la acel ciclu. Aceasta este o estimare digitală, fără măsurarea sunetului în cameră.

## Instalare și revenire

Actualizează din Marketplace sau extrage `M1S-0.37.39-RT2.zip` în directorul de configurare HA, peste integrarea existentă. Verifică poziția fișierului `custom_components/aqara_m1s_zigbee_router/manifest.json`. Repornește Home Assistant Core. Pe routerele audio compatibile configurate pentru RT2, integrarea instalează automat `group_rt2_5s` separat, cu verificare SHA-256 și cu aceeași rezervă de spațiu. La prima instalare transferul poate dura. Coordonatorul dedicat rămâne exclus.

Pentru revenire, oprește grupul, restaurează 0.37.38 din Marketplace sau arhiva anterioară și repornește Core. Ambele versiuni utilizează același binar RT2.38.

## Verificări și compilare

Din arhiva cu surse, cu Python 3.11 sau ulterior, PyYAML și Zig, se pot rula comenzile de mai jos. Pentru comparația binară între versiuni, transmite calea arhivei de instalare 0.37.38 ca argument pentru `verify.py`. Testele rulează local.

```sh
python -B verify.py
python -B test_prefill.py zig
zig cc -target mipsel-linux-musl -mcpu=mips32 -static -Os -s -Wall -Wextra -Werror native/receiver.c -o custom_components/aqara_m1s_zigbee_router/hub_audio/group_rt2
```

Verificarea compară suma binarului distribuit. O recompilare cu alt compilator poate genera o sumă diferită.
