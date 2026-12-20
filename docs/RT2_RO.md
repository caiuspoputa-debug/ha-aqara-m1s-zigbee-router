# Aqara M1S Zigbee 0.37.43 · RT2.38

## Reluarea automată după repornire în 0.37.43

La pornire, integrarea înregistrează ca playere doar routerele audio. Până în 0.37.42, verificarea grupului număra și coordonatorul Zigbee dedicat. Într-o configurație cu șase routere și un coordonator, Home Assistant aștepta șapte înregistrări și ajungea la limita de 30 de secunde, cu mesajul `membership_not_settled`.

În 0.37.43, intrările dezactivate și cele cu rolul confirmat `coordinator` sunt excluse. Intrările active cu rol necunoscut rămân în numărătoare. Redarea automată poate începe când routerele sunt înregistrate, selecția a rămas stabilă timp de două secunde și toate playerele selectate sunt conectate și pregătite. Cele două secunde se referă doar la stabilizarea selecției. Pornirea Home Assistant, pregătirea playerelor și preîncărcarea audio durează separat.

Pentru verificare, consultă atributele grupului după reluarea postului. Când toate playerele sunt disponibile, `startup_membership_settled` trebuie să fie `true`, `startup_restore_fallback_reason` trebuie să fie `null`, iar `startup_selected_receiver_count` trebuie să corespundă cu `startup_selected_member_count`. Valoarea `startup_restore_max_wait_seconds` rămâne 30. Dacă un router lipsește, grupul poate începe cu playerele disponibile la expirarea termenului, iar routerul se poate alătura ulterior.

## Cum citim rezerva în 0.37.42

RT2 trimite nivelul măsurat după predarea unui bloc către ALSA și momentul măsurătorii pe ceasul hubului. HA interoghează hubul și la jumătatea intervalului de o secundă, dacă nu există o citire recentă sau o comandă în curs. Interogările folosesc canalul de control existent. Trimiterea sunetului continuă în paralel.

În 0.37.41 HA scădea din rezervă întregul timp dintre trimiterea cererii și primirea răspunsului. Dacă o cerere petrece 800 ms pe drum și hubul măsoară bufferul la sosire, măsurătoarea poate avea doar câteva milisecunde la primire. În 0.37.42 o probă rapidă din ultimele cinci secunde permite o estimare mai precisă a momentului măsurării pe același hub. Corecția cere același flux, progres coerent al blocurilor și o estimare de timp plauzibilă. HA păstrează o marjă pentru deriva ceasurilor. O întârziere pe drumul de întoarcere rămâne inclusă în vechimea probei.

Dacă nu există un reper bun se aplică estimarea conservatoare anterioară. Fără o nouă măsurătoare validă rezerva continuă să scadă. Întârzierea trimiterii din HA și nivelul memoriei de pe hub sunt mărimi diferite. De exemplu, cu o probă de 4.963 ms veche de 4.262 ms, rezerva estimată este 701 ms. După marja de siguranță rămân cel mult 201 ms. Un decalaj de trimitere de 1.155 ms nu dovedește câte date au ajuns la player.

## Când se pierd toate conexiunile audio

În 0.37.40, după ce dispărea ultimul receiver, primul care revenea pornea cu aproximativ o secundă de audio, deși contorul grupului indica o umplere completă. În 0.37.41, Home Assistant păstrează ora programată pentru primul bloc al fluxului. Dacă toate conexiunile cad și sursa continuă, folosește acel reper pentru a calcula blocul de la care trebuie reluată redarea. Mai multe huburi care revin în același timp pornesc pe aceeași axă de timp.

Integrarea folosește istoricul comun de șase secunde. Trimite prima tranșă, programează pornirea și completează bufferul cu datele din istoric, apoi continuă cu datele noi. Când fluxul era deja preîncărcat și există suficient audio, ținta este din nou aproximativ cinci secunde. Dacă umplerea inițială era parțială, aceasta continuă progresiv, în limita datelor sursei. Golurile din istoric, o sesiune înlocuită sau oprirea anulează încercarea. Când există un hub activ cu ceas valid, ceilalți se aliniază în continuare la acesta.

O pierdere de date mai lungă decât rezerva poate produce o pauză audibilă. Refacerea rezervei protejează redarea după restabilirea conexiunii.

## Cum se recuperează o întârziere

O întârziere de o secundă la trimiterea datelor declanșează verificarea rezervei fiecărui hub. Integrarea folosește măsurătorile ceasului și, între ele, solicită periodic nivelul bufferului pe conexiunea existentă. Cererile sunt separate de trimiterea audio și se fac cel mult una simultan pe fiecare conexiune.

Home Assistant păstrează pentru fiecare conexiune o estimare a rezervei confirmate. Scade din ea timpul scurs, inclusiv timpul de răspuns și vechimea măsurătorii pe hub. Doar o măsurătoare validă de la un bloc audio mai nou poate mări rezerva. Un răspuns lipsă sau neutilizabil lasă timpul să se scurgă. Un raport de buffer gol sau de redare oprită anulează rezerva.

La fiecare verificare, dacă mai există timp după marja de 500 ms și întârzierea încape în capacitatea RT2, integrarea păstrează fluxul chiar dacă ultima interogare HA a eșuat. După două expirări TCP de 1,25 secunde se poate aștepta o singură dată în plus pentru aceleași date, cel mult 2,005 secunde și în limita rezervei. Celelalte huburi continuă pe ceasul comun.

Închiderea conexiunii, pierderea istoricului audio necesar sau o eroare ALSA confirmată permit izolarea hubului afectat. Oprirea manuală, excluderea din grup, redarea individuală și sunetele prioritare își păstrează prioritatea. Pornirea, corecția de viteză și dimensiunile bufferelor rămân cele din 0.37.40.

## Redare în grup

Fiecare router RT2 poate stoca 143 de blocuri de câte 35 ms, în total 5.005 ms. Creșterea față de cele 96 de blocuri anterioare costă aproximativ 206 KiB RAM pe hub. Parametrii ALSA și algoritmul de corecție a ceasurilor rămân cei din 0.37.37.

Pornirea păstrează pragul de preîncărcare din HA, primele 60 de blocuri pentru Radio Browser sau 40 pentru celelalte surse și comanda comună de pornire la 300 ms. La surse scurte se folosesc blocurile disponibile.

După primele 16 perioade, integrarea poate trimite un bloc suplimentar la fiecare opt perioade, dacă există date decodate în avans. În HA se păstrează cel puțin 29 de blocuri la fiecare astfel de transfer. Trimiterea se oprește la ținta de 143 de blocuri. Redarea continuă la viteza normală. La lipsa temporară a datelor, grupul consumă mai întâi avansul acumulat. O sursă live care transmite strict în timp real poate rămâne sub țintă.

Hubul care revine preia istoricul de pe ceasul comun. După primele maximum 65 de blocuri primește comanda de pornire, apoi restul istoricului pe propria conexiune. La finalul natural, HA așteaptă confirmarea golirii, în limita a aproximativ 7 secunde. Oprirea manuală poate anula imediat acest proces.

## Diagnostic

În atributele entității de grup apar următoarele valori.

- `group_receiver` indică `rt2` când este activ noul receiver.
- `rt2_buffer_capacity_ms` indică 5005 ms.
- `rt2_buffer_ms` arată rezerva efectivă de PCM în memoria fiecărui hub, după predarea unui bloc către ALSA. De exemplu, la capacitate maximă se pot vedea 4970 ms. Măsurarea se face periodic, de regulă la aproximativ o jumătate de secundă. O valoare nulă indică o probă absentă sau expirată.
- `rt2_sample_age_ms` indică vechimea estimată în ms a ultimei probe confirmate pentru fiecare conexiune. Este nulă dacă lipsește o confirmare validă.
- `rt2_remaining_ms` estimează rezerva rămasă în momentul actualizării atributelor, înaintea marjei de 500 ms. Valoarea zero poate indica și lipsa unei măsurători valide.
- `rt2_last_recovery` reține ultima verificare de recuperare pe hub în sesiunea curentă. Include tipul problemei, motivul deciziei, întârzierea, ultima valoare raportată, estimarea și timpul suplimentar permis. `confirmed_ms` este nivelul confirmat, `sample_age_ms` este vechimea folosită la decizie, iar `timing_credit_ms` este partea din timpul cererii exclusă din vechime cu ajutorul reperului rapid. `buffered` indică o rezervă utilizabilă. `no_safe_reserve` indică epuizarea timpului permis. `closed`, `history` și `alsa` indică o conexiune închisă, lipsa istoricului sau o problemă la ieșirea audio.
- `rt2_buffer_deferrals` numără amânările pentru fiecare hub în timpul redării. Un incident poate genera mai multe amânări. Un dicționar gol indică zero amânări.
- `rt2_history_rejoins` numără huburile reconectate pe baza ceasului păstrat de HA în fluxul curent. Cele care se aliniază ulterior la un hub activ intră numai în contorul general `single_receiver_rejoins`.
- `rt2_extra_sent_ms` arată avansul suplimentar trimis de HA.
- `group_offset_ms` arată estimarea decalajului de ceas. O valoare nulă indică lipsa unei comparații valide la acel ciclu. Aceasta este o estimare digitală, fără măsurarea sunetului în cameră.

## Instalare și revenire

Actualizează din Marketplace sau extrage `M1S-0.37.43-RT2.zip` în directorul de configurare HA, peste integrarea existentă. Verifică poziția fișierului `custom_components/aqara_m1s_zigbee_router/manifest.json`. Repornește Home Assistant Core. Pe routerele audio compatibile configurate pentru RT2, integrarea instalează automat `group_rt2_5s` separat, cu verificare SHA-256 și cu aceeași rezervă de spațiu. La prima instalare transferul poate dura. Coordonatorul dedicat rămâne exclus.

Pentru revenire, oprește grupul, restaurează 0.37.42 din Marketplace sau arhiva anterioară și repornește Core. Ambele versiuni utilizează același binar RT2.38.

## Verificări și compilare

Din arhiva cu surse, cu Python 3.11 sau ulterior, PyYAML și Zig, se pot rula comenzile de mai jos. Pentru comparația binară între versiuni, transmite calea arhivei de instalare 0.37.42 ca argument pentru `verify.py`. Testele rulează local.

```sh
python -B verify.py
python -B test_prefill.py zig
zig cc -target mipsel-linux-musl -mcpu=mips32 -static -Os -s -Wall -Wextra -Werror native/receiver.c -o custom_components/aqara_m1s_zigbee_router/hub_audio/group_rt2
```

Verificarea compară suma binarului distribuit. O recompilare cu alt compilator poate genera o sumă diferită.
