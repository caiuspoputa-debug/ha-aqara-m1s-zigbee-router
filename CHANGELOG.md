# 0.37.53 · Istoric M1S și rezervă adaptivă pentru radio online

## Istoric Home Assistant

La grupurile M1S mari, diagnosticele pe huburi puteau depăși limita Recorder de 16.384 de octeți. Home Assistant omitea atunci toate atributele actualizării din istoric. Versiunea 0.37.53 exclude de la arhivare diagnosticele voluminoase și contoarele care se schimbă continuu. Aceste informații rămân disponibile în timp real. Sursa, volumul, MUTE, apartenența la grup și opțiunea de reluare după repornire se păstrează.

## Radio online în grup

Pornirea păstrează pragul de 2,5 secunde. După pornire, când sursa trimite audio în avans, rezerva comună din Home Assistant crește treptat de la o capacitate de 4 secunde până la aproximativ 15 secunde. Limita exactă este de 428 de blocuri PCM a câte 35 ms, adică 14,98 secunde. Un post care transmite strict în timp real poate menține o rezervă mai mică.

Sunt eligibile posturile Radio Browser redate prin HTTP sau HTTPS și fluxurile HTTP directe identificate prin metadate ICY. Fișierele locale, USB, Cast și playerele individuale păstrează comportamentul anterior. Ceasul comun, rezerva RT2 de 5 secunde și istoricul de 6 secunde pentru resincronizare rămân neschimbate.

În Instrumente pentru dezvoltatori → Stări, selectează `media_player.m1s_media_group`. Atributul `source_buffer_ms` arată cât audio este disponibil în HA, iar `source_buffer_limit_ms` indică limita curentă. Ambele valori sunt în milisecunde. Nu sunt necesare modificări în YAML sau pe huburi.

# 0.37.52 · Gestionarea sunetelor WAV și pornirea routerelor M1S

- În Configurare → Încarcă sunete WAV sau ZIP se poate trimite un singur WAV, un lot pregătit cu bifa „Mai adaug un fișier înainte de transfer” sau un ZIP cu WAV-uri direct în arhivă. La ultima selecție lasă bifa dezactivată și apasă Trimite. Destinația rămâne `/data/musics/music-ch`. Sunt acceptate WAV PCM mono la 32 kHz / 32 biți sau 16 kHz / 16 biți, maximum 20 MiB pe fișier, 64 fișiere și 64 MiB pe lot.
- Se verifică lotul înainte de scriere și spațiul real înaintea fiecărui transfer. Pe `/data` rămâne o rezervă de 8 MiB. La refuz, dialogul indică spațiul liber, necesarul și rezerva. Se ia în calcul și copia temporară când există deja un WAV cu același nume.
- Se transferă un singur WAV odată. Integrarea compară dimensiunea și SHA-256 pe hub înainte de înlocuire și din nou după redenumire. Dacă apare o eroare, lotul se oprește. Fișierele deja confirmate rămân pe hub.
- La ștergere, verifică lista și confirmă explicit. Se verifică toate căile înainte de prima ștergere, apoi dispariția fiecărui fișier. Nu se șterg directoare și nu se acceptă legături simbolice sau fișiere din `music-us`. Ștergerea confirmată este definitivă. Lista de butoane se actualizează și după o operație parțială.
- Ecoul Telnet nu mai declanșează un mesaj fals de ocupare a UART. Când MQTT IO deține într-adevăr portul, accesul direct rămâne blocat.
- La pornire, sincronizarea MQTT IO așteaptă inițializarea JN5189. Pentru versiunile fără marcaj de pornire se aplică o perioadă de grație de 120 de secunde. După o citire inițială lux eșuată se permite o singură relansare controlată și se cere confirmarea unei publicări noi.

# 0.37.51 · Chenare alternate pe pagina integrării M1S

- În tema deschisă standard, fundalurile huburilor alternează între alb și gri deschis. În tema întunecată, contrastul se adaptează la culorile temei.
- Titlul și dispozitivul au același fundal. Un hub indisponibil păstrează marcajul **🔴 Indisponibil** și culoarea corespunzătoare poziției sale în listă.
- Integrarea încarcă automat modulul vizual. Acesta se aplică doar paginii M1S. Comenzile, numele și ID-urile entităților rămân neschimbate.

După actualizare, repornește Home Assistant și reîncarcă pagina în browser sau redeschide aplicația Companion.

# 0.37.50 · Păstrarea numelor după repornire

- La pornirea Home Assistant și la reîncărcarea integrării, routerele și coordonatorul păstrează titlul ales în Home Assistant. Integrarea folosește numele de la instalare doar dacă titlul lipsește.
- La schimbarea adresei IP, integrarea actualizează prefixul titlului și păstrează numele ales. Numele dispozitivului rămâne separat, iar ID-urile entităților rămân neschimbate.
- Dacă redenumești un hub offline, marcajul **🔴 Indisponibil** reapare la următoarea verificare a conexiunii. La reconectare, marcajul dispare și numele se păstrează.

După actualizare, repornește Home Assistant. Dacă versiunea veche a înlocuit deja un titlu, redenumește acea intrare o singură dată din meniul ei.

# 0.37.49 · Sincronizare MQTT pe M1S cu BusyBox 1.22

- Remediază blocarea sincronizării MQTT pe routerele fără comenzile `rmdir` și `cmp`. Un director de blocare gol, rămas de la versiunile vechi, este ignorat după cel puțin două minute. Integrarea îl lasă intact și folosește un fișier temporar cu ID-ul procesului pentru operațiile noi.
- Compară suma de control a configurației existente înainte de a scrie pe flash. Dacă un router are deja datele corecte, dar încă rulează cu vechiul topic AUTO sau cu o configurație de rulare mai veche decât fișierul brokerului, integrarea repornește doar serviciul MQTT IO activ.
- Transferă scriptul în pachete de maximum patru linii și verifică integritatea înainte de execuție. Transferul incomplet se oprește înainte de a modifica fișierele.
- Păstrează protecția pentru mentenanță UART, alerte audio și coordonatorul dedicat.

După instalare, repornește Home Assistant. Verifică pe fiecare router senzorul **MQTT configuration**, actualizarea telemetriei și apoi butonul fizic.

# 0.37.48 · Repornire automată MQTT IO pe routerele M1S

- Schimbarea serverului MQTT, a portului, a utilizatorului sau a parolei repornește serviciul activ din `/data/m1s_router/mqtt_io_service.sh`, chiar dacă topicul a rămas același. Hubul rămâne pornit.
- Dacă brokerul a fost salvat de o versiune anterioară, integrarea reîncarcă setările când fișierul brokerului este mai nou decât configurația de rulare.
- La schimbarea simultană a brokerului și a IP-ului, o singură repornire aplică ambele modificări. Topicurile fixe se păstrează. Salvarea acelorași setări pe un router sincronizat nu declanșează altă repornire.
- După repornire, integrarea verifică procesul, topicul, reconectarea și publicarea inițială. Dacă lipsesc confirmări, reîncearcă după cel puțin 60 de secunde. Routerele offline se sincronizează când revin.
- Coordonatorul dedicat și serviciile MQTT IO dezactivate rămân excluse de la repornire. Sunt păstrate protecțiile pentru alertele audio și mentenanța UART.

Pentru instalare manuală, extrage folderul `custom_components` din `M1S-0.37.48-MQTT-IO.zip` în directorul de configurare Home Assistant și repornește Home Assistant. Verifică senzorul **MQTT configuration** și evenimentele butonului fizic pe fiecare router.

# 0.37.47 · Test Wi-Fi la pornire pentru Only Coordinator

- Opțiunea **Test la pornire** pregătește o singură încercare pe o rețea WPA2 diferită, înainte de pornirea serviciilor Wi-Fi Aqara. Activarea întrerupe temporar conexiunea Zigbee2MQTT.
- Verifică asocierea, DHCP, gateway-ul local indicat, portul Telnet și stabilitatea conexiunii. La eșec sau întrerupere în timpul testului, coordonatorul restaurează vechiul profil și IP-ul static ori modul DHCP.
- Fereastra de configurare afișează motivul după reconectare. Dacă Home Assistant nu primește rezultatul, afișează „Rezultat neconfirmat”. Poți consulta din nou **Ultimul test Wi-Fi la pornire** după ce coordonatorul este accesibil.
- Scriptul Wi-Fi pentru routere este identic cu cel din 0.37.46. Actualizarea nu pornește singură testul.
- Testare locală cu întreruperi simulate. Funcționarea pe coordonatorul fizic rămâne de verificat. [Instrucțiuni și limite](docs/WIFI_BOOT_RO.md).

# 0.37.46 · Transfer Telnet verificat pentru schimbarea Wi-Fi

- Trimite cel mult șapte linii pe pachet și verifică numărul, lungimea și suma de control pentru fiecare pachet. Verifică și întregul script decodat.
- Retransmite pachetul neconfirmat. Dacă sesiunea se întrerupe, reia transferul în memorie pe o conexiune nouă. Comenzile de pregătire și pornire nu se repetă automat.
- Afișează o eroare specifică la epuizarea încercărilor. Scriptul de conectare nativă și recuperare de la pornire rămâne identic cu cel din 0.37.45.
- [Probe pe M1S și limitele testării](docs/WIFI_RO.md). Testele pe hub au vizat exclusiv transferul în memorie cu date fictive.

# 0.37.45 · Conectare Wi-Fi nativă Aqara

- Hubul salvează și verifică profilul anterior și configurația IP înainte să modifice proprietățile persistente sau să ceară conectarea prin `mbasis_cli`.
- După o repornire a serviciului Wi-Fi, verifică SSID-ul conectat, adresa DHCP, masca și gateway-ul. Păstrează recuperarea de la pornire din 0.37.44, inclusiv pentru întreruperea alimentării în timpul revenirii.
- Adaugă motive explicite pentru SSID identic și interfață sau MAC incompatibile. Păstrează codul audio, RT2 și Zigbee din 0.37.44.
- [Teste locale și limitele recuperării](docs/WIFI_RO.md). Schimbarea fizică a rețelei nu a fost testată cu această versiune.

# v0.37.44 — Schimbare Wi-Fi cu revenire automată

- Hubul păstrează profilul Wi-Fi și configurația IP anterioară până la confirmarea rețelei noi. Dacă proba eșuează încearcă revenirea imediată. Dacă se întrerupe alimentarea înainte de confirmare, încearcă restaurarea la pornire.
- Înainte de deconectare, integrarea verifică identitatea hubului, posibilitatea de revenire și scriptul DHCP compatibil cu BusyBox. Instalarea păstrează rețeaua și împerecherile Zigbee existente.
- Păstrează comportamentul audio din 0.37.43. Verificările de citire au trecut pe hardware. Schimbarea rețelei și întreruperile de alimentare au fost simulate local. Vezi [ghidul Wi-Fi](docs/WIFI_RO.md).

# 0.37.44b2 · Compatibilitate Wi-Fi cu BusyBox 1.22.1

- Compararea numelui rețelei folosește `length($0)` în awk. Verificarea se oprește dacă profilul sau numele lipsesc.
- Înainte de deconectare, integrarea identifică și verifică scriptul DHCP care aplică adresa, gateway-ul și DNS-ul. Transmite calea prin opțiunea `-s` atât pentru test, cât și pentru revenirea la DHCP.
- Versiunea păstrează excluderea coordonatorului dedicat la reluarea radioului și rezerva RT2 de cinci secunde.

# 0.37.44b1 · Schimbare Wi-Fi cu recuperare locală

- Înainte de deconectare, integrarea verifică MAC-ul, configurația activă și posibilitatea de revenire la pornire. Testul folosește un profil Wi-Fi temporar.
- Hubul verifică asocierea, SSID-ul, adresa primită prin DHCP și accesul la gateway. La eșec sau întrerupere înainte de confirmare, revine la configurația anterioară.
- Se păstrează excluderea coordonatorului dedicat la reluarea radioului, verificarea routerelor lipsă, sincronizarea și rezerva RT2 din 0.37.43.

# v0.37.43 — Reluarea radioului fără așteptarea coordonatorului Zigbee

- La reluarea automată a radioului după repornirea Home Assistant, grupul exclude din numărătoare coordonatorul Zigbee dedicat. În 0.37.42, grupul putea aștepta 30 de secunde chiar dacă toate playerele selectate erau pregătite.
- Grupul păstrează cele două secunde de stabilizare a selecției și verifică fiecare player selectat. Dacă un router audio întârzie, rămâne limita de 30 de secunde și posibilitatea de a intra în grup mai târziu.
- Sincronizarea, bufferul de cinci secunde, estimarea rezervei din 0.37.42, volumul și executabilul RT2.38 rămân neschimbate.

# v0.37.42 — Măsurarea rezervei audio RT2 pe fiecare hub

- Home Assistant verifică rezerva audio a fiecărui hub RT2 și la jumătatea intervalului obișnuit de o secundă, dacă legătura de control este liberă.
- Când cererea ajunge târziu la hub, integrarea poate folosi ora la care RT2 a măsurat efectiv rezerva. Timpul petrecut de răspuns pe drum se scade în continuare.
- Atributul `rt2_sample_age_ms` arată vechimea probei confirmate. În `rt2_last_recovery` apar nivelul confirmat, vechimea și corecția de timp folosite la ultima decizie.
- Capacitatea rămâne 5.005 ms pe hub, cu o marjă de 500 ms. Se păstrează executabilul RT2.38, pornirea, controlul volumului, sincronizarea, revenirea în grup și funcțiile Zigbee.

# v0.37.41 — Refacerea rezervei RT2 după deconectarea tuturor huburilor

- După pierderea tuturor conexiunilor audio, primul hub revenit folosește ceasul inițial al fluxului și istoricul PCM. În 0.37.40 rezerva putea rămâne la aproximativ o secundă.
- Cu sursa activă și istoric suficient, bufferul revine la aproximativ cinci secunde. Huburile care revin împreună folosesc același reper. Dacă un receiver redă deja, sincronizarea continuă după ceasul lui.
- Atributul `rt2_history_rejoins` arată câte reveniri din fluxul curent au folosit reperul păstrat de Home Assistant.
- Se păstrează executabilul RT2.38, pornirea inițială, controlul de volum, corecția vitezei, protecția la pierderi temporare și funcțiile Zigbee.

# v0.37.40 — Continuitate la pierderi temporare de comunicație RT2

- Integrarea scade timpul scurs din ultima rezervă confirmată pe fiecare hub. O măsurătoare ratată, repetată sau întârziată nu poate prelungi artificial așteptarea.
- Un hub deja activ poate continua după o interogare HA eșuată. Marja rămâne 500 ms. O conexiune închisă sau un buffer gol anulează perioada de recuperare.
- Verificarea acceptă și o rezervă utilizabilă mai mică de o secundă. Așteptarea TCP suplimentară ajunge la maximum 2,005 secunde, în limita rezervei, fără retrimiterea datelor.
- Atributele `rt2_remaining_ms` și `rt2_last_recovery` arată rezerva estimată și ultima decizie pentru fiecare hub.
- Ceasul comun, pornirea, bufferele, executabilul RT2.38 și funcțiile Zigbee rămân neschimbate.

# v0.37.39 — Verificarea rezervei RT2 înainte de deconectare

- Când trimiterea întârzie cu cel puțin o secundă, HA verifică dacă hubul are suficient audio până la următoarea verificare. Rezerva estimată ține cont de vârsta măsurătorii și de o marjă de 500 ms.
- După două expirări TCP consecutive, HA poate aștepta suplimentar o singură dată pentru aceleași date. Verificarea este independentă pentru fiecare hub.
- Atributul `rt2_buffer_deferrals` numără amânările. O eroare confirmată declanșează în continuare recuperarea individuală.
- Se păstrează receiverul RT2.38, parametrii de pornire, sincronizarea și dimensiunile bufferelor.

# v0.37.38 — RT2 cu buffer progresiv

- Mărește capacitatea pe hub de la 96 la 143 de blocuri PCM. Păstrează pragurile inițiale și sincronizarea din 0.37.37.
- Trimite în avans numai audio disponibil. La întreruperi scurte folosește mai întâi avansul acumulat.
- Afișează rezerva măsurată pe hub în `rt2_buffer_ms` și avansul de transport în `rt2_extra_sent_ms`.
- Extinde istoricul pentru revenirea individuală și așteaptă golirea la finalul natural înainte de relansarea sursei.
- Instalează receiverul separat, păstrând binarul precedent. Vezi [ghidul RT2](docs/RT2_RO.md).

# v0.37.24 — Recuperare Zigbee2MQTT cu pauză explicită

- Păstrează bifa Pauză numai ca opțiune a utilizatorului. Dacă suplimentul se oprește, supravegherea publică `offline` și reia verificările înainte de pornire.
- Limitează seria la trei încercări cu așteptare progresivă. Bugetul se reface după 60 de secunde de funcționare confirmată sau la un boot nou al coordonatorului ori la salvarea configurării.
- O configurare eșuată blochează pornirea printr-o stare separată de eroare, păstrată la reîncărcare. Pauzele salvate de versiunile anterioare sunt păstrate.

# v0.37.23 — Transfer Telnet confirmat pentru sincronizarea MQTT

Corectează transmiterea scriptului de verificare MQTT către hub: blocul Base64
este trimis în comenzi scurte, confirmate individual pe aceeași sesiune Telnet.
Comanda finală rulează numai după confirmarea tuturor segmentelor. Dacă apare
o eroare, sesiunea se închide și sincronizarea poate fi reluată integral la
următoarea încercare. Nu se reia un segment pe o sesiune care și-a pierdut variabilele.

Include corecțiile 0.37.22: EntityCategory.DIAGNOSTIC și importul necesar pentru
senzori, plus IP-ul hubului și traceback în avertismentele MQTT. Păstrează fixul
Cast 0.37.21. Transferul audio și scriptul de recuperare MQTT nu sunt modificate.


# 0.37.22 — Sensor category compatibility and MQTT diagnostics

- Fix diagnostic sensor registration by importing EntityCategory and using
  EntityCategory.DIAGNOSTIC instead of plain strings in both diagnostic classes.
- Include the hub IP and exception traceback when Router MQTT synchronization
  fails. Keep warning severity and the existing 60-second retry behavior.
- Preserve the 0.37.21 continuous Cast tail fix and all audio runtime files.


# 0.37.21 — Continuous Cast tail preserved through temporary source starvation

- Restrict non-destructive source waiting to recognized continuous Cast WAV URLs.
- Flush the existing partial PCM batch, retain the TCP writer and receiver, and
  wait for actual source data using the existing 35ms period and 5s stall limit.
- Keep the buffered tail; do not run remote STOP or prefill a new receiver merely
  because the HA source queue temporarily becomes empty. Add no silence frames
  or clock offsets.
- Preserve normal buffers, pacing, radio recovery, genuine transport recovery
  and group synchronization. Explicit Stop/source replacement cancels the wait.
- The user's 0.37.20 warning confirms the destructive rebuffer path executed.
  Its upstream starvation trigger remains unverified; local tests are not an
  acoustic test on the user's hub. See [TEST_REPORT.json](docs/archive/TEST_REPORT.json) for current results.

## Historical: 0.37.20 TEST - Router MQTT topic recovery after IP change

- Extend the existing Router background MQTT synchronization to include the
  current host in its target and reconcile AUTO topics even without saved
  shared-broker settings. Reload/reconnect no longer leaves an enabled agent
  running with the previous IP suffix.
- Restart only a stale/stopped enabled Router agent, using an isolated Telnet
  client. Confirm the runtime topic and new subscription/publication markers;
  old log messages are not accepted as proof of recovery.
- Preserve physical availability while retrying a failed/deferred recovery.
  Do not restart an already-correct agent on every watchdog poll.
- Leave dedicated Coordinators, disabled/missing agents, explicitly pinned
  topics, stable button IDs, broker credentials, audio and firmware untouched.
  Active WAV receivers and explicit UART maintenance defer recovery.
- Preserve the complete 0.37.19 device-registry fix and repository-root ZIP
  layout. Source-only TEST release; no live deployment or GitHub publication.
- Add isolated regressions; exact executed results are in [TEST_REPORT.json](docs/archive/TEST_REPORT.json).

## Historical: 0.37.19 TEST — device-registry API compatibility

- Replace four deprecated `async_get_device` identifier lookups with
  `async_get_device_by_identifier(identifier, entry.entry_id)` on supported HA.
  Older HA uses an enumeration limited to the owning config entry.
- Resolve device-trigger ownership through the current domain helper; avoid
  deprecated `DeviceEntry.config_entries` reads on new HA, retaining a fallback
  only for older APIs.
- Preserve existing device identifiers, entity unique IDs and identity-migration
  behavior. No removal/re-addition or repeated Zigbee pairing is required.
- Audio runtime is byte-identical to 0.37.18; Coordinator/Zigbee2MQTT guard
  remains unchanged from 0.37.17. Integration and automation deliverables stay
  strictly separate; this archive contains no automation files.
- Document the Home Assistant 2026.10.2 warning fix and distinct API-removal
  schedules in DEVICE_REGISTRY_COMPAT_RO.md, with official references.
- TEST only. Final local results are identified in [VALIDATION.txt](docs/archive/VALIDATION.txt).
  No Home Assistant installation/restart or live hardware validation.

## Historical: 0.37.18 TEST — priority sound mute policy

- Priority stored WAVs, sound buttons and priority-WAV `play_url` bypass
  individual and group media mute by default without changing player mute state.
- Add `respect_mute: true` to opt a service request into the legacy individual
  hub-mute behavior. Group mute remains a control for group media only.
- Use explicit `volume_percent` as temporary alert gain; when omitted, use the
  current raw individual hub slider before mute. A zero slider remains silent.
- Keep the media handover and closed-ALSA acknowledgement before alert gain;
  restore current media gain before resume/rejoin, including error, cancellation
  and manual volume/mute changes made during the alert.
- Keep ownership/token protection during sound replacement so stale cleanup
  cannot stop a newer sound or overwrite its temporary gain.
- Keep integration and automation deliverables strictly separate. This
  integration archive contains no automation files; automation deliverables
  are distributed separately. No repeated hub/Zigbee pairing is required.
- Separate WAV calls retain normal resume behavior between calls. This change
  does not add a multi-alert session across the delays between repeated WAVs.
- Preserve the 0.37.17 Coordinator/Zigbee2MQTT guard without changes, together
  with existing group timing, transport, buffering and Stop protections.
- TEST only. Final automated results are identified in [VALIDATION.txt](docs/archive/VALIDATION.txt).
  No Home Assistant installation/restart, live audio or hardware validation.

## Historical: 0.37.17 TEST — coordinator recovery guard

The following entries describe historical releases. Any historical automation
examples mentioned below are external to this integration archive.


Arhiva completa a integrarii Aqara M1S. Nu este o imagine de firmware si nu
inlocuieste aplicatia Zigbee2MQTT. Include toate fisierele versiunii 0.37.16,
cu modulele noi de supraveghere si preflight RCP.

Configure → Supraveghere Zigbee2MQTT pe intrarea coordinator permite alegerea
suplimentului exact, a topicului MQTT si a portului RCP. La activare, pornirea
suplimentului este trecuta pe manual si watchdog-ul Supervisor este dezactivat;
dezactivarea supravegherii restabileste politica originala verificata.

La caderea coordonatorului: starea bridge MQTT devine offline si suplimentul
este oprit. La revenire: stop confirmat, reset runtime RCP, stabilizare,
proba exclusiva Spinel/PHY, inchiderea probei, start Z2M si confirmare noua.
Entitatile raman in registru si devin indisponibile, nu se sterg.

Documentatia principala este COORDINATOR_GUARD_RO.md. Codul audio nu este
modificat. Nu s-a instalat nimic si nu s-a facut test pe hardware in aceasta sesiune.

Pentru o publicare ulterioara: continutul arhivei merge in radacina repository-ului
ha-aqara-m1s-zigbee-router. Manifestul este 0.37.17; versiunea trebuie marcata
pre-release TEST pana dupa testele de acceptanta pe coordonatorul real.
Nu s-a creat si nu s-a publicat vreun release GitHub.

## 0.37.16 TEST - Handover before notification volume

- Add optional `play_sound.volume_percent`, without changing the shared slider.
- Claim sound priority and stop media first; require a real closed-ALSA reply
  before applying notification gain. A residual owned receiver is cleaned once;
  busy or unconfirmed audio cannot receive the louder gain.
- Restore current media gain before individual resume or group release, including
  failed startup, cancellation, replacement and manual changes during playback.
- Pending/coalesced media gain requests cannot overwrite the temporary WAV gain;
  hub mute/unmute still applies. Receiver recovery re-confirms normal gain.
- Remove Fine Volume Trim, its offset and the obsolete registered entity. Keep
  main volume IDs and 0.01% precision. Correct the WAV route diagnostic.
- Include migrated Living and Dormitor doorbells without global-volume writes.
- Retain all group clock, PCM history, buffering, batching, Stop and receiver
  commands byte-for-byte. No deployment or live acoustic validation for this build.

## 0.37.15 TEST - Single WAV playback and idle fast start

- Explicitly pass `-x 1` to the hub's customized Aplay for stored and URL WAVs.
  Its binary defaults to three playbacks with two-second sleeps between them.
- Keep audio ownership and generation invalidation, but skip the individual
  remote Stop and fixed settle delay when no transport/start is active.
- An in-flight group preparation still requires remote cleanup and settle.
- Check ALSA availability before starting any WAV; on an explicit pre-start
  BUSY response, clean only the integration radio receiver and try once more.
  Never replay on a timeout or uncertain acknowledgement.
- Reuse one private serialized Telnet audio channel; disconnect on errors,
  reconnect on the next command, and never close the Zigbee UART relay.
- Preserve per-WAV volume acknowledgement, shared gain, trim, mute, group
  timing, 105 ms batching and all existing PCM buffers/prefill.
- Log separate lock/previous-WAV/priority/volume/start timings to diagnose
  request acceptance. These do not measure acoustic onset.
- Local tests cover idle/active/in-flight priority, gain failure, BUSY fallback
  and persistent-channel failures. No deployment or live latency claim.

## 0.37.14 TEST - Direct WAVs and shared hub-local volume

- Play stored WAVs directly on the Router through ALSA, without transfer to
  Home Assistant, FFmpeg processing or per-volume WAV copies.
- Apply one dedicated local ALSA software control to WAV, individual media
  and group receivers. Keep radio decoding in HA, with unscaled PCM transport.
- Retain the WAV-volume number unique ID as an alias of media volume.
  Restore the media level, not the former independent WAV level. Existing WAV
  volume automations now affect radio too; Fine Volume Trim remains available.
- Provision versioned assets with space checks, SHA256 verification, atomic
  replacement and no Coordinator installation or firmware changes.
- Retain priority, playback-intent checks, recovery, Stop, the common 35 ms
  clock, 105 ms batching and existing buffers/prefill.
- Add local tests for owned-job Stop, replacement, cancellation, failures,
  gain coalescing, unchanged payloads, volume aliases and Coordinator guards.
- Prototype: full live handover, WAV conversion, acoustic group synchronization
  and end-to-end latency still need verification. No deployment or HA restart.

## 0.37.13 TEST - Fixed 105 ms audio TCP batches

- Set the group and individual TCP batch target to 105 ms: three whole PCM
  periods, 13,440 bytes. Keep the existing 35 ms clock and common boundaries.
- Correct the diagnostic minimum for exact whole-period targets; target, minimum
  and maximum now all report 105 ms. Maximum batch periods/bytes are 3/13,440.
- Change no buffers, gain, receiver commands, Stop, recovery or synchronization
  methods. All other component files, including audio_batch.py, remain identical.
- Pass 157 local tests, covering ordered six-member fanout, individual audio,
  mute, EOF, recovery and 8.75 simulated hours of exact 105 ms boundaries.
- Comparison build only: interruptions, noise and acoustic synchronization
  must be checked on real playback. No automatic installation or HA restart.

## 0.37.12 TEST - Intermediate audio TCP batch target

- Target 300 ms on average for group and individual audio TCP writes instead
  of 490 ms. Use 8/9 whole PCM periods: 280/315 ms and 35,840/40,320 bytes.
- Derive both paths' boundaries from the existing 35 ms PCM sequence using
  integer arithmetic. No additional timer, resampling or cumulative rounding
  drift. Group members retain common batch boundaries and byte order.
- Preserve sample format, gain, prefill, buffers, recovery and the 0.37.11 Stop
  fix. Expose target/min/max intervals and maximum batch bytes in diagnostics.
- Pass 155 local automated tests, including EOF, mute, six receivers, socket
  failures and over eight hours of simulated boundary arithmetic. Real acoustic
  synchronization and noise reduction still require listening after deployment.

## 0.37.11 TEST - Group Stop pipe cleanup

- Cancel the original PCM and stderr consumers before starting dedicated
  discard readers. Drain both FFmpeg pipes while waiting for process exit.
- Prevent unread, paused stdout from turning an ordinary Stop into a process
  timeout and hard transport reset. Retain bounded terminate/kill fallback
  for a genuinely unresponsive child.
- Keep cancellation cleanup responsible for killing and reaping the child;
  stopped PCM is discarded, never forwarded to hubs.
- Reproduce the old failure with real subprocess pipe backpressure and test
  the production Stop path, reader handoff, forced kill and cancellation.
- Preserve all playback clocks, TCP burst settings, ALSA commands, group
  recovery and individual-player code from 0.37.9. This is not a new fix for
  acoustic desynchronization or a change to the Wi-Fi traffic mitigation.

## 0.37.9 TEST - Less frequent audio TCP writes

- Combine 14 clocked PCM periods into one 62,720-byte TCP write every 490 ms,
  for the group and individual players. The 35 ms sample clock, PCM format,
  gain processing, ALSA commands, prefill and shared group timeline are unchanged.
- Release group bursts at common sequence boundaries, directly from the shared
  history. Intentional batching is not counted as a slow receiver fault.
- Flush a short tail at EOF; discard pending individual data on Stop, source
  replacement, receiver recovery and source rebuffering.
- Keep independent slow-receiver isolation, mute silence and common cohort
  recovery. Expose the transport batch size in diagnostic attributes.
- Controlled listening suggested rarer/larger Wi-Fi transfers were quieter.
  This is an experimental mitigation, not a guarantee of noise removal or
  unchanged acoustic synchronization. Validate both on real music after install.

## 0.37.8 TEST - Automatic sound inventory recovery

- Use the existing Hub Connectivity coordinator to refresh sound buttons
  when a Router returns online; retry failed enumeration on subsequent updates.
- Keep scans in entry-owned background tasks, without blocking HA startup or
  introducing helpers, extra sensors, manual refresh buttons or hub daemons.
- Require a successful hub-side scan completion response before replacing
  the inventory. Failed or partial scans preserve existing sound entities.
- Subscribe to the existing sound-list signal and coalesce concurrent updates;
  unsubscribe and cancel pending scans when the config entry unloads.
- Preserve sound unique IDs, playback, group synchronization, volume, MQTT,
  Coordinator-only behavior and network configuration from 0.37.7.
- Read-only checks found 62 non-system WAV files on .221-.225 and 47 on .226.
  This release does not restore missing .226 files or repair hub storage.
- No live integration installation, hub write, service change or restart.

## 0.37.7 TEST - Common receiver recovery without reopening the source

- Stage late receivers silently; remove independent history replay/catch-up
  admission, which aligned the sender cursor but not receiver audio queues.
- Coalesce recovery for three seconds and enforce a 60-second automatic
  alignment cooldown while healthy receivers exist. At the broadcaster
  checkpoint, rebuild the eligible receivers and send the same fresh prefill;
  preserve FFmpeg, the radio connection, gain and shared sequence space.
- Audit cached, fresh, plausible ALSA queue changes with three confirmations;
  reject stale/slow/impossible samples and transport catch-up. This is a timing
  proxy, not an acoustic measurement. No blind periodic rebuild or per-hub
  resampling is enabled.
- Preserve fault isolation and exponential retry history; reset retry counters
  only after 30 seconds of admitted playback. Guard admission/health results
  against Stop, source changes and individual/WAV ownership races.
- Add host IP to group diagnostics and logs, with an entry-ID keyed detailed
  map so duplicate Router names cannot hide individual receivers.
- Preserve the dedicated-Coordinator profile from 0.37.6, individual media,
  WAV, hundredth-percent volume, MQTT and network configuration modules.
- Local async simulations and regression checks only; no live deployment,
  firmware, hub-storage access or overnight acoustic validation in this build.

## 0.37.5 TEST - Hundredth-percent individual volume

- Preserve every individual player's `volume_level` to four decimal places,
  allowing real `0.01%` software-gain adjustments instead of rounding them to
  `0.1%`.
- Report the individual volume step as `0.01%` and use the same precision for
  native volume-up and volume-down calls.
- Retain the `0.37.4` group-volume precision, group synchronization, receiver
  recovery and all audio transport behavior unchanged.

## 0.37.4 TEST - Hundredth-percent group volume

- Preserve group `volume_level` to four decimal places, allowing real
  `0.01%` software-gain adjustments instead of rounding them to `0.1%`.
- Report the group volume step as `0.01%` and use that step for native
  volume-up and volume-down calls.
- Keep individual-player volume, fine per-hub trim, group synchronization,
  receiver recovery and every transport path unchanged from `0.37.3`.

## 0.37.3 TEST - Single-member quarantine recovery

- Replaces the automatic complete receiver-cohort rebuild introduced in
  `0.37.2`. Live testing showed that one slow Coordinator could pause all six
  receivers, produce repeated `late join could not obtain shared PCM history`
  failures and cause healthy Router sockets to report `Connection lost`.
- A confirmed cursor lag, shared-history overrun, two consecutive TCP drain
  timeouts or three consecutive stale/XRUN ALSA samples now quarantines only
  the affected member. Healthy receivers, the common playout clock and FFmpeg
  continue without a group-wide pause or automatic timeline restart.
- Keeps the 1.25-second TCP drain timeout so a blocked member is detected while
  its position is still inside the four-second shared history. The first
  timeout remains tolerated.
- Fixes retry accounting for late joins. The failure counter is reset only
  after history prefill, catch-up and live admission all succeed. Failed joins
  therefore back off through approximately 1.5, 3, 6, 12 and 15 seconds rather
  than repeatedly restarting the remote receiver at the shortest interval.
- Restores the ALSA stale/XRUN requirement from two to three consecutive probes
  to avoid acting on one transient receiver sample.
- Adds `quarantined_hubs`, `member_prepare_failures`, `member_last_error` and
  `automatic_cohort_rebuild_enabled` group diagnostics.
- Keeps the explicit `resync_media_group` service as the only path that restarts
  the complete shared timeline. Individual playback remains byte-identical to
  `0.37.1` and `0.37.2`.

## 0.37.2 TEST - Hard-loss group receiver realignment

- Fix the impossible recovery budget where one tolerated 5-second TCP drain
  timeout already exceeded the 4-second shared PCM history window.
- Use a 1.25-second drain budget; two consecutive failures are detected within
  the shared history window instead of silently preserving an old position.
- Detect one member reaching 1 second of shared-cursor lag even before a TCP
  drain timeout expires, so a delayed receiver cannot remain audibly behind.
- Treat a shared-history overrun, two consecutive drain timeouts or two
  confirmed ALSA stale/XRUN samples as proof that acoustic synchronization was
  lost.
- On proven loss, briefly pause the common broadcaster, rebuild the complete
  receiver cohort from one identical history position and resume the existing
  FFmpeg source. Healthy hubs are no longer left playing against an
  approximately rejoined late receiver.
- Coalesce simultaneous faults into one bounded repair and apply a 10-second
  cooldown. If a cohort repair is no longer possible, fall back to isolating
  only the affected member.
- Keep the individual player transport byte-identical to 0.37.1 and retain the
  Coordinator unload protection, connectivity, Zigbee, MQTT IO and WAV paths.
- Add deterministic simulations for light lag, one tolerated drain timeout,
  confirmed TCP/ALSA loss and receiver-only repair with FFmpeg kept alive.

## 0.37.1 TEST - Coordinator-safe integration reload

- Never stop the Coordinator's persistent TCP/UART relay on integration
  unload, reload or update. Only local Home Assistant sockets are closed.
- Preserve cleanup of temporary Router sideband UART tunnels.
- Add regression coverage proving that Coordinator close cannot execute the
  remote `UART_STOP_COMMAND` while Router cleanup still can.
- Preserve all deterministic radio, availability, MQTT IO, WAV and Zigbee
  behavior from `0.37.0`.

## 0.37.0 TEST - Deterministic radio playback and bounded group recovery

- Report `buffering` while an individual or group source is filling or
  recovering its PCM buffer instead of showing a false playing state.
- Classify individual playout-clock rebases as TCP timeout, slow TCP drain or
  Home Assistant scheduler/other-await delay, and expose the last lag, cause
  and TCP drain duration as entity diagnostics.
- Make group Play requests deterministic with a latest-request-wins token, so
  slow media-source/title resolution cannot start an older station after a
  newer Play or Stop request.
- Release every individual player suspended by the group after normal Stop or
  hard reset, while preserving a newer group Play request that arrives during
  shutdown.
- Rebuild only one group receiver after three consecutive five-second ALSA
  stale samples. One bad sample never rebuilds a hub and no member fault
  restarts the shared source.
- Bound restored group startup to 30 seconds. Prefer the complete selected
  cohort, then start the available hubs and let missing hubs join later.
- Increase the manual Play cohort grace from 300 ms to one second so healthy
  hubs entering together receive the same initial prefill more consistently.
- Keep adaptive synchronization, per-hub resampling and periodic automatic
  receiver resync disabled. The shared PCM timeline and common playout clock
  remain the only group timing source.
- Preserve the dual-path hub connectivity, MQTT IO, Zigbee, WAV upload,
  deletion and stored-sound behavior from `0.36.9`.

## 0.36.9 TEST - Defined dual-path hub connectivity

- Define `Hub Connectivity` as physical hub reachability: MQTT IO online or a
  successful fresh Telnet TCP probe is sufficient.
- Mark a hub unavailable only when neither independent path can reach it,
  preventing online hubs from becoming unavailable during MQTT startup or an
  MQTT-agent interruption.
- Keep MQTT `offline` from falsely setting coordinator success; it now triggers
  the same dual-path connectivity evaluation as the permanent watchdog.
- Accept a fresh non-retained MQTT state or telemetry packet as proof that the
  agent has recovered, while stale retained packets cannot revive an offline
  MQTT path.
- Add the active `connection_source` (`mqtt`, `telnet` or `none`) as an
  attribute of the always-readable Hub Connectivity sensor.
- Preserve audio, WAV upload, media-group, Zigbee, RGB, lux and shared MQTT
  behavior from `0.36.8`.

## 0.36.8 TEST - Coherent MQTT hub availability

- Make the retained MQTT availability topic authoritative for Coordinators and
  for Routers that have confirmed the persistent on-hub MQTT agent.
- Route every MQTT state, telemetry and availability change through the main
  coordinator refresh instead of falsely marking an `offline` message as a
  successful update.
- Use only the retained availability topic to change MQTT online/offline state,
  so a stale retained telemetry/state payload cannot revive an offline hub.
- Keep `Hub Connectivity`, the red unavailable device label and all dependent
  entities in one state: WAV buttons, media controls, ring light and sensors now
  become unavailable together and recover automatically on `online`.
- Preserve the complete audio, upload, media-group, Zigbee, RGB, lux and shared
  MQTT implementations from `0.36.7`.

## 0.36.7 TEST - Reliable single-WAV upload preflight

- Check the 8 MiB `/data` reserve before opening the progress dialog, so a
  full hub immediately asks the user to delete unused sounds instead of showing
  an indefinite spinner.
- Use a short-lived Telnet client for Configure-flow and service uploads,
  preventing runtime polling or audio commands from holding the shared client
  lock.
- Pace 64 KiB TCP chunks for the slower BusyBox `nc` receiver while preserving
  final size and MD5 verification.
- Keep deletion, playback, MQTT, Zigbee, RGB, lux, radio and media-group
  synchronization unchanged from `0.36.6`.

## 0.36.6 TEST - Fast stored-WAV commands on upgraded Routers

- Let Routers with MQTT IO agent `1.1.1` prepare and stop the existing stored-WAV
  TCP receiver through persistent MQTT instead of opening a Telnet command for
  every button press.
- Require an explicit retained `sound_mqtt: true` capability from each Router;
  Routers without it automatically keep the established Telnet WAV path.
- Preserve the complete audio path after preparation: Home Assistant FFmpeg,
  TCP ports `12347`/`12348`, hub `aplay`, the 500 ms end cushion, WAV priority
  and restoration of the previous individual or group playback.
- Leave radio, play/stop/pause, both volume systems, mute, PCM transport, media
  group synchronization, Zigbee, RGB and illuminance behavior unchanged.

## 0.36.5 TEST - Single WAV upload with visible byte progress

- Remove ZIP upload from the Configure flow and accept one WAV per operation,
  matching Home Assistant's native single-file selector.
- Show the selected filename and determinate progress throughout the hub
  transfer instead of leaving an apparently frozen dialog.
- Send the TCP payload in measured 64 KiB chunks and report fallback
  Telnet/Base64 progress in bounded intervals.
- Keep 100% reserved for a transfer that passed the existing hub-side size and
  MD5 checks.
- Keep playback, WAV priority, radio, media-group synchronization, MQTT IO,
  Zigbee and deletion behavior unchanged from `0.36.3`.

## 0.36.3 TEST - Clean individual-audio shutdown without a hub watchdog

- Stop the exact hub-side individual `nc`/`aplay` receiver before Home
  Assistant closes its local TCP writer during an orderly integration unload or
  restart. This prevents the final ALSA fragment from repeating while Home
  Assistant restarts.
- Add no polling loop, heartbeat, resident watchdog or other recurring work on
  the hub. A complete host or power loss that prevents orderly unload is
  deliberately not monitored, avoiding extra load on the M1S.
- Keep the individual PCM format, buffering, FFmpeg pacing, radio/WAV priority,
  volume behavior and recovery policy unchanged from `0.36.2`.
- Keep `media_group.py` byte-identical to `0.36.2`; synchronized group playback
  and its shared timeline are not modified.
- Keep MQTT IO, Zigbee, Ring Light, illuminance, WAV catalog/deletion and
  storage limits unchanged.

## 0.36.2 TEST - Protected system WAV catalog and direct deletion

- Reserve `/data/musics/music-us` exclusively for factory-reset system sounds.
- Hide every WAV in `music-us` and its subdirectories from Home Assistant sound
  buttons and from the multi-delete selector; remove stale sound entities after
  the next successful catalog refresh or integration reload.
- Reject `music-us` paths in the upload-path and deletion validators, and repeat
  the protection in the on-hub deletion command before touching any file.
- Delete explicitly selected non-system WAV files directly, without creating or
  retaining an archive under `/data/m1s_sound_backups`.
- Keep the separate confirmation popup, clearly label deletion as permanent,
  preflight the complete manifest and require the reported deleted count to
  match the confirmed selection.
- Preflight the complete WAV/ZIP upload batch before the first write, account
  for replacement files, and reject the whole batch if it would leave less
  than 8 MiB free on `/data`; apply the same reserve to `upload_sound`.
- Keep the 500 ms stored-WAV end cushion and all MQTT, Zigbee, RGB, lux, media,
  synchronization and firmware behavior unchanged from `0.36.1`.
- Verify that the existing no-data guards remain present without editing audio:
  individual playback stops its receiver before source rebuffering, while group
  playback keeps zero PCM on the one shared timeline.

## 0.36.1 TEST - Reliable batch WAV deletion and fixed confirmation popup

- Split WAV deletion into two Home Assistant steps: file selection first, then a
  short confirmation popup that stays fully visible regardless of list length.
- Transfer the selected paths as a temporary Base64 manifest in bounded chunks,
  create one mandatory archive with BusyBox `tar -T`, and delete only after the
  archive succeeds.
- Parse only a runtime-generated success marker, preventing Telnet command echo
  from being accepted as a successful backup or deletion.
- Reject unsafe paths and preserve the `/data/musics/*.wav` boundary for every
  entry in the deletion manifest.
- Increase the clean stored-WAV end cushion from 400 ms to 500 ms before remote
  stop and restoration of remembered playback.
- Verify the complete deletion path on Coordinator `192.168.0.220` with 12
  temporary WAV files: one archive contained all 12, all 12 were deleted, test
  artifacts were removed, and the 64 existing WAV files remained intact.

## 0.36.0 TEST - Persistent Router MQTT IO

- Add one persistent on-hub MQTT agent for Router Ring Light, 30-second
  illuminance and diagnostic telemetry.
- Derive every Router IO topic from the hub's current IPv4 suffix; historical
  entity IDs never select an MQTT topic.
- Keep physical-button MQTT unchanged and keep all Router radio,
  play/stop/pause, volume, FFmpeg/aplay and media-group synchronization paths
  unchanged from `0.35.0`.
- Increase only the clean stored-WAV end cushion from 200 ms to 400 ms before
  remote stop and restoration of the remembered playback, preventing the last
  milliseconds of a WAV from being cut short.
- Prevent legacy A5/A6 Telnet UART sessions once the Router agent is enabled.
- Preserve the explicit Router rejoin action through a bounded UART maintenance
  window that stops the agent, performs A7, then restores the agent; the window
  self-recovers after 90 seconds if Home Assistant disconnects.
- Reject retained state or telemetry whose published role does not match the
  config entry role.
- Keep old Router installations compatible: they continue using the proven
  UART A5/A6 fallback until the Router MQTT upgrade is explicitly activated.

## 0.35.0 - Persistent Coordinator MQTT IO

- Move Coordinator Ring Light, one-minute illuminance and diagnostic telemetry
  from per-command Telnet to one persistent on-hub MQTT agent.
- Keep Router RGB/lux behavior unchanged and derive Coordinator topics from the
  current hub address (`m1s/220/...`), independent of historical entity IDs.
- Prepare and stop stored Coordinator WAV playback over MQTT while preserving
  the established priority sequence: suspend current playback, play WAV, then
  restore the remembered individual/group playback.
- Keep radio/group audio transport and synchronization unchanged; MQTT never
  carries the audio stream.
- Prefer retained MQTT availability for the Coordinator watchdog and retain a
  Telnet connectivity fallback while the agent is unavailable.
- Require staged activation after the Home Assistant update so the former
  Telnet sideband poller and the persistent agent cannot run together.

## 0.34.2 - Confirmed availability and reconnect state preservation

- Confirm a watchdog check with up to three two-second Telnet connection attempts
  before reporting failure instead of treating one 750 ms accept delay as an outage.
- If all attempts fail, keep the existing immediate offline transition and media
  member isolation; no playback, synchronization or media-group code is changed.
- Run the stock red boot-ring cleanup only during the integration's initial setup,
  never after every reconnect.
- Preserve and restore the last requested Router ring-light state after a confirmed
  offline/online cycle.

## 0.34.1 - Isolated Coordinator RGB and one-minute lux

- Expose Ring Light and Illuminance for a confirmed Coordinator role using only
  the `M1S_IO_V2` sideband helper.
- Run sideband work through a fresh Telnet client that is disconnected without
  invoking Router UART cleanup.
- Read Coordinator lux once every minute using one start/get conversion.
- Keep failures local to Ring Light and Illuminance; audio, hub availability,
  MQTT and Zigbee2MQTT remain independent.

## 0.34.0 - Recovery from the confirmed 0.32 base

- Preserve the confirmed 0.32 sound, media, MQTT, network, button and Router behavior.
- Remove every Home Assistant path that can stop the Coordinator.
- Remove the experimental Coordinator sideband client and all RGB/lux polling.
- Keep Zigbee2MQTT and the Coordinator relay untouched by the integration.
- Place the mandatory WAV deletion confirmation above the file list so it is
  visible without scrolling through the complete sound collection.

## 0.31.0 - Integration-wide MQTT configuration

- One persisted broker address, port and account for all Router/Coordinator hubs.
- Validate broker CONNACK before saving; retain previous settings on failure.
- Atomic hub configuration update with backup; retries and per-hub diagnostic state.
- Preserve button topic IDs and existing GPIO/radio behavior. New hubs inherit common settings.
- No live deployment performed; isolated tests do not replace Home Assistant/hardware validation.

## 0.30.0 - Persistent role safety, verified Coordinator path, and restored v0.21.15 behavior

- Keep v0.30.0 as the base and preserve the Coordinator/Router runtime role, Coordinator ON/OFF, role persistence, and Router-only RGB/lux/rejoin protections.
- Restore the v0.21.15 physical-button watcher migration from 100 ms polling to 20 ms polling while preserving the same 0.8 s double-click window, 1.2 s HOLD threshold and 0.5 s HOLD repeat timing.
- Remove the redundant Home Assistant `Refresh Sound List` button entity again; successful upload/delete continues to rebuild the sound entities through config-entry reload.
- Restore deletion visibility for every `.wav` below `/data/musics`, including original Aqara sound folders.
- Retain the v0.30.0 safety additions for sound deletion: explicit confirmation and mandatory on-hub backup before deletion.
- Upload behavior is unchanged and remains restricted to `/data/musics/music-ch`.

- Keep role detection independent of IP addresses: Router hubs retain RGB/lux, while hubs reporting the Coordinator runtime hide Router-only UART entities.
- Persist the last confirmed role in the Home Assistant config entry so an offline Coordinator cannot fall back to Router behavior during HA startup.
- Record the completed Aqara M1S hardware checks: exact flash/readback, Spinel 4.3, channel 20 network formation, MAC traffic, ON/OFF and reboot recovery.
- Keep LAB status because real-device pairing, bidirectional device traffic and Zigbee2MQTT restart recovery are still pending.
- Preserve all existing media, network, button and confirmed sound-backup behavior.

## 0.3.0 - Coordinator + Router role detection

- Keep the existing integration domain for in-place Router upgrades.
- Detect the Coordinator runtime and replace Router Rejoin with Coordinator ON/OFF.
- Add a Coordinator switch backed by the real relay/reset state.
- Suppress Router RGB/lux UART traffic while the ZOH RCP owns the serial link.
- Extend confirmed sound deletion to every direct `/data/musics/music-*` regional directory.
- Create a mandatory on-hub backup archive before deleting selected sounds.
- Keep uploads in `music-ch` and never delete sounds automatically.
- Mark the RCP and ZOH hardware path as unvalidated on Aqara M1S.

## 0.21.13 - Clean restored group startup

- Keep the v0.21.12 one-shared-buffer audio engine unchanged: one live PCM fanout buffer, one common sequence, per-hub cursors, and the existing late add/remove behaviour.
- Arm a startup gate immediately when Home Assistant restores a playing M1S Media Group so member-switch restoration cannot accidentally start the source on the first fast hub.
- Auto-resume after HA startup/reload waits until every enabled Aqara entry has registered, group membership has settled, and every currently selected hub is online with its group receiver connected. FFmpeg and the common initial prefill start only after that complete cohort is ready.
- A temporarily offline selected hub therefore delays only the automatic restored PLAY; manual Play remains available and keeps the normal v0.21.12 behaviour.
- Do not force STOP/PLAY when a hub is added to or removed from the group during normal playback; live shared-buffer rejoin remains unchanged.
- Disable routine drift diagnostic logging and move its baseline/summary messages to DEBUG. Genuine transport/offline/overflow failures remain warnings.

## 0.21.12 - One shared HA fanout buffer

- Built from v0.21.10, retaining the stable v0.21.8 audio engine and read-only diagnostics; the v0.21.11 per-chunk deadline scheduler is not included.
- Remove the independent HA-side PCM queue from every group member. All aligned hubs now consume by sequence cursor from one shared 4-second PCM history/fanout buffer.
- Keep one common sequence/timeline for the whole group. A slow hub can no longer accumulate a private HA PCM timeline; if its cursor falls behind the shared history window, only that hub is isolated and later rejoins from shared history.
- Keep the existing source jitter/prebuffer, TCP receiver, FIFO, aplay/ALSA settings, 35 ms PCM period, 1.4 s remote prefill, and all individual media-player behavior unchanged.
- Add shared-buffer diagnostics: per-hub shared cursor/lag, shared lag spread, shared sequence, shared buffer depth and oldest/newest sequence. Diagnostic labels include hub IP so identically named hubs remain distinguishable.
- No adaptive rate correction, per-chunk HA deadline scheduling, automatic periodic resync, or DAC-clock manipulation is enabled.

## 0.21.10 - Read-only group drift diagnostics

- Built directly from v0.21.8; v0.21.9 rate correction is not included.
- Group audio transport, PCM fanout, 35 ms pacing, buffering, prefill, receiver start/stop and all individual media-player behavior remain unchanged from v0.21.8.
- Add diagnostic-only sampling of each active group hub's ALSA `delay` after a 20 s warm-up. No measured value can change playback.
- Establish an independent baseline per aligned hub and track current delay, delta from baseline, least-squares trend in ms/min, and an estimated ppm derived from ALSA-buffer growth/shrinkage over the latest 5-minute window.
- Emit a visible `M1S GROUP DRIFT BASELINE` warning once per hub and one `M1S GROUP DRIFT DIAGNOSTIC` warning approximately every 30 s with all aligned hubs and the current inter-hub ALSA-delay spread.
- Expose the same measurements as `M1S Media Group` state attributes (`drift_member_delay_ms`, `drift_member_delta_from_baseline_ms`, `drift_member_trend_ms_per_minute`, `drift_member_estimated_ppm`, `drift_latest_alsa_delay_spread_ms`).
- The ppm value is explicitly diagnostic: it is inferred from ALSA buffer trend and is not claimed to be a direct DAC/acoustic clock measurement.

## 0.21.7 - Precise static IP input

Replace the final-octet slider with an always-visible numeric box in both static-IP forms. Keep the current subnet, initial octet and 2-254 range. Network operations and hub scripts are unchanged.

## 0.21.5 - Support the hub's minimal BusyBox lock cleanup

- Live read-only diagnosis confirmed that the hub has no rmdir applet; the old lock remained after the calculation repair in 0.21.4.
- Use the available rm -r command for the owned candidate lock and for abandoned-lock cleanup. Preserve the pending-operation/process checks and refuse symlink cleanup.
- Extend the checksum-gated repair to both the original v0.9 script and the calculation-only repair from 0.21.4. Apply only on static-IP submission and retain a backup.
- Ten local regression tests pass, including missing-rmdir reproduction and stale-lock recovery through the actual integration command. The proposed transformation and syntax were also checked read-only with the hub's real shell.
- No live network settings were changed during these checks. The user initiates the end-to-end test in Home Assistant.

## 0.21.4 - Correct the hub-side static address calculation

- Repair the reproduced v0.9 shell bug: validating the gateway overwrote the requested final octet. A request for .200 became .1 and was rejected as the router address.
- On static-IP submission, repair only the known v0.9 script with checksum verification, a backup and atomic replacement. Unknown scripts and pending candidates are not overwritten.
- Verify the requested candidate exactly; after confirmation wait for the same MAC to report static mode and the new active address before completing the flow.
- Limit candidate verification attempts and report activation failures explicitly.
- Label the field with the current subnet, such as 192.168.0.___, and default to the current final octet. No additional confirmation switch.
- Local regression tests cover the original defect, corrected lifecycle, rollback and client verification. A live address change remains for the user to initiate from Home Assistant.

## 0.21.3 - Stale network-lock recovery and direct submit

- Recover an abandoned `/tmp/m1s_network.lock` only when there is no pending candidate and no active candidate process, then continue the user-requested static-IP test.
- Remove the extra IP confirmation switch. Static mode shows only the final IPv4 number; choosing DHCP or submitting the static number starts the existing safe workflow directly.
- Report manager-busy, address-in-use, candidate-unreachable and MAC-identity failures explicitly in the Home Assistant form.

## 0.21.2 - Mode-specific network controls and proven Telnet session

- Show only the DHCP/static selector on the network overview. The final IPv4 control and confirmation appear only after static mode is selected; DHCP has a confirmation-only page.
- Send network commands through the integration's already authenticated Telnet client so the candidate reaches the hub.
- Keep the Telnet-echo fix and bound candidate verification to finish before the hub's 120-second rollback deadline.

## 0.21.1 - Distinct network-manager detection build

- Publish the corrected network manager detection as a distinct Home Assistant version so updates cannot be confused with an earlier cached 0.21.0 build.
- Use a fresh dedicated Telnet connection for every network-address operation and log the exact failure in Home Assistant.
- Keep safe static IPv4, MAC identity, frozen MQTT topic and IP-sorted entry titles from 0.21.0 unchanged.

## 0.21.0 - Safe static IPv4 and stable physical identity

- Add DHCP/static address management in initial setup and Configure. Static changes accept only the final octet on the current /24, are applied temporarily, verified against the hub Wi-Fi MAC and confirmed before the config entry host changes.
- Keep the same Home Assistant config entry, entities and device by migrating device identity from host/IP to the Wi-Fi MAC.
- Keep the physical-button MQTT topic frozen to its original hub ID, independent of later IP changes.
- Return the hub to persistent DHCP mode automatically before every Wi-Fi network change.
- Prefix every Home Assistant config-entry title with its current IPv4 address so hubs appear in address order (for example `.200`, `.201`, `.202`). Device names remain in the `friendly name - IP` form.
- Detect the hub network manager only from its executed status frame; stock Telnet command echo can no longer create a false "manager missing" result.
- Network-address operations use a fresh dedicated Telnet connection instead of the coordinator's long-lived session; failures now include the actual exception in the Home Assistant log.
- Requires hub bundle v0.9. Audio, Zigbee and the v0.20.14 WAV upload paths are unchanged.

## 0.20.14 - Strict v0.20.13 base: single IP + complete progress + immediate upload reload

- Built directly from the supplied v0.20.13 package. No delete, radio, media, Zigbee, Wi-Fi or other unrelated behavior is changed.
- Show the hub IP in one place only: the Home Assistant device row. A stale IP in the config-entry title is removed, and the device name is re-applied after platform setup from the same wlan0 source used by the WiFi IP sensor.
- Preserve the v0.20.13 TCP upload and Base64 fallback paths. Only progress reporting is added inside those existing paths; exact 100% is emitted only after the existing upload verification returns successfully.
- After confirmed 100%, the upload flow queues reload immediately with no one-second upload delay. The delete/normal Finish path is unchanged.

## 0.20.13 - Restore fast upload and show real progress

- Revert the ZIP transfer changes from v0.20.12 and restore the proven v0.20.11 client upload path exactly, with no batch delay, final `sync`, batch-size verification or extra hub command.
- Show Home Assistant's native determinate progress bar while the already validated WAV files are uploaded sequentially. Progress is calculated in Home Assistant from completed WAV bytes and adds no work on the hub.
- Close the completed progress flow first, then keep the delayed automatic integration reload introduced in v0.20.12.
- Open multi-delete with zero selected files and reject an empty submission, preventing the first sound from being deleted accidentally.
- Keep the v0.20.11 accidental radio-drop recovery, visible device IP and all unrelated behavior unchanged.

## 0.20.12 - Close sound dialog before reload

- Return the completed options-flow result immediately after a successful upload or delete, allowing the Home Assistant popup and spinner to close.
- Run the config-entry reload as a separate delayed Home Assistant task so reload can no longer block the frontend response.
- Upload ZIP batches through TCP only, with a short per-file settling interval; never start the resource-heavy Telnet/Base64 fallback for a batch.
- Require a final hub ACK after stopping the upload listener, flushing storage with `sync` and verifying every destination size. Only then close the popup and schedule reload.
- Reject overlapping upload attempts and release the shared hub command lock between batch files so normal status checks can still run.
- Keep all v0.20.11 audio-drop, visible-IP, ZIP and multi-delete changes unchanged.

## 0.20.11 - Clean radio-drop recovery and automatic sound reload

- Stop the hub's individual audio receiver as soon as a radio source underruns, clearing the buffered audio tail instead of feeding silence while FFmpeg reconnects.
- Rebuild and prefill the receiver only after PCM returns, so an accidental stream drop resumes without the repeated end-of-audio stutter.
- Append the configured host/IP to an existing Home Assistant user-renamed device as well as to the integration-provided device name.
- Close the sound-management dialog and reload the config entry automatically after a successful WAV/ZIP upload or multi-file delete.
- Keep ZIP as the batch format. Home Assistant extracts it and uploads the WAV members individually; no TAR support is required on the hub.

## 0.20.10 - Device IP and friendlier sound batches

- Append the configured hub host/IP to the Home Assistant device name and update existing registry entries on reload.
- Show managed WAV files as a native checkbox list for one-step multi-delete instead of a repeated dropdown picker.
- Keep ZIP as the batch format: archives are decoded by Home Assistant and only their WAV members are sent individually to the Linux hub.
- Accept common Windows/browser ZIP MIME variants and identify generic uploaded ZIP data by archive contents.
- Audio transport, buffering, synchronization and recovery behavior are unchanged from v0.20.9.

## 0.20.9 - Quiet expected handoff logging

- Mark intentional single-player teardowns (group handoff, priority sound, explicit Stop and integration shutdown) so stale TCP/FFmpeg cleanup is not reported as an audio fault.
- Do not rebuild the individual receiver when a fault arrives during an already-requested teardown.
- Downgrade expected Broken pipe / writer-close cleanup, superseded requests, receiver start, diagnostic snapshots, low-buffer/catch-up notices and intermediate receiver-rebuild steps to DEBUG.
- Keep one INFO line for a successful real TCP receiver recovery. Watchdog restart attempts are INFO; retry exhaustion, failed recovery, real unexpected FFmpeg/PCM termination and unreaped processes remain WARNING/ERROR.
- Audio transport, buffering, ICY/Cast metadata, group synchronization and volume behavior are otherwise unchanged from v0.20.8.

## 0.20.8 - Safe external track metadata

- Add a metadata-only service for the YouTube Cast add-on, covering group and individual M1S media players.
- Require an exact active media-content ID before changing title, artist or channel attributes.
- Do not issue transport commands, probe the single-client stream or alter synchronization.

## 0.20.7 - Do not probe single-client YouTube Cast transports for ICY

- Fixes a regression introduced by passive ICY probing: the M1S YouTube Cast bridge permits one HTTP audio consumer and replaces that consumer when another connects. A metadata probe could therefore disconnect FFmpeg before discovering that the response has no ICY metadata.
- The shared metadata reader now excludes the current `/stream/<receiver>/<serial>.wav` and legacy `/audio/<receiver>/<token>/<serial>` Cast URL formats BEFORE any HTTP request. This applies to group and individual players, custom hosts/ports, restored URLs and query parameters.
- Radio metadata reading remains enabled. Player code, station naming, playback, buffers, synchronization and watchdog policy are unchanged from v0.20.6.
- This fixes the known Cast/ICY connection conflict only. It does not claim to fix YouTube RPC failures, missing queue entries, disabled autoplay or every phone progress/reconnection issue.
- Validation: zero HTTP requests for excluded transports; existing synthetic ICY framing/parser/cancellation tests; Python syntax and JSON; other integration files byte-identical to v0.20.6 except manifest. No live HA/hub test.

## 0.20.6 - Passive ICY for individual players

- Every active individual player now uses the same independent ICY reader as the group. `media_title` exposes the track, `media_artist` the artist when separable, and `media_channel` the station.
- Existing source/station name lookup and `last_media_title` persistence are preserved. ICY station headers are a fallback only. Without track metadata the existing source title remains visible.
- Metadata connections are cancelled and track fields cleared on a new playback intent, transport replacement/stop, source failure, suspension and unload. Callbacks check both playback generation and process identity so obsolete readers cannot overwrite a new session. Each player owns separate metadata state.
- No changes to FFmpeg arguments, PCM transport, volume, receiver commands, group synchronization or recovery policy. Metadata errors only retry the metadata reader, never STOP/PLAY or resync.
- The supplied individual-player scrolling YAML works unchanged. Metadata still depends on the station exposing ICY on its direct resolved HTTP(S) URL; playlist/HLS parsing is not added. Each active HTTP(S) player probes its source and keeps an additional connection only when ICY is available, consuming additional stream bandwidth.
- Passed syntax/JSON validation and synthetic parser, framing, cancellation, independent-player, source-switch, old-callback and station-preservation checks. No live Home Assistant/hub validation was available.

## 0.20.5 - Passive ICY radio metadata

- Separate asynchronous HTTP reader requests `Icy-MetaData: 1` and reads `StreamTitle` using `icy-metaint`. No changes to FFmpeg arguments, PCM, buffers, receiver timing or synchronization.
- Group `media_title` shows the song; `media_artist` uses the first `Artist - Title` separator. Without a separator, the whole value is the title and artist is unset.
- Existing station-name resolution (`extra.title`, resolved source title/name, Radio Browser lookup, Media Source browse) is preserved, including restart persistence. `media_channel` uses that name; `icy-name` is only a fallback when the existing name is unavailable.
- Without a song title, `media_title` retains the existing source-name fallback. Empty StreamTitle clears the song; zero-length metadata keeps the previous song. Old track data is cleared on stop/source change/restart and metadata disconnect.
- Reader errors retry only the metadata connection with bounded backoff; they never trigger STOP/PLAY, resync, or the audio watchdog. The reader is cancelled on transport stop/replacement/shutdown. Adaptive/per-buffer sync remains disabled.
- This uses one additional radio HTTP connection and its bandwidth. Stations must expose ICY directly on the resolved HTTP(S) URL; playlist/HLS parsing is not added. Servers without `icy-metaint` are closed immediately. Metadata timing is station-dependent and is not aligned to buffered audio.
- Validation: Python syntax, JSON parsing, synthetic ICY stream and lifecycle/regression checks. No live Home Assistant/hub playback test was available.

## 0.20.4 - Manual shared-timeline resync, no adaptive/per-buffer sync

- Based directly on v0.20.1 NO-ADAPTIVE-SYNC, not on the failed v0.20.2/v0.20.3 experiments.
- Added `aqara_m1s_zigbee_router.resync_media_group` as a manual shared-timeline realignment path.
- Manual resync performs one controlled group transport restart from the remembered source and has a 20 s cooldown.
- Manual resync refuses to leave only one hub playing: it requires at least two eligible receivers to be ready during the 4 s cohort window, otherwise it cleans the group transport and reports `cohort_not_ready`.
- Adaptive sync remains disabled; per-member resampling/rate correction is not enabled.
- Automatic drift/stale ALSA probes are diagnostic only; they no longer rebuild one receiver just because one hub looks like an outlier.
- The failed v0.20.3-style pause-and-rebuild receiver cohort is not scheduled automatically.

## 0.20.1 - Adaptive sync disabled for group-stability test

- Based directly on v0.20.0.
- Single functional change: `ADAPTIVE_SYNC_ENABLED = False` in `media_group.py`.
- Keeps jitter buffer 4.0 s, initial prebuffer 2.5 s, rebuffer resume 2.0 s, remote prefill 1.4 s, cohort grace 0.30 s, clean STOP/source-switch, Radio, YT/YTM transport, individual playback, membership, watchdog and recovery unchanged.
- README files updated only to identify v0.20.1 and state that adaptive sync is disabled.

## 0.20.0 - Clean individual source switching + current documentation

- Baseline remains the proven 0.10.32 runtime; no group timing, buffering, adaptive-sync, Radio, Zigbee, mapping, volume, WAV, button or Wi-Fi behavior is changed.
- Individual media source changes now stop the exact hub-side port 12346 receiver/aplay before detaching the old FFmpeg/TCP transport, matching the clean source-switch ordering already used by the group.
- If that remote pre-stop succeeds, the new individual receiver starts without a second redundant stop; if it fails, the normal start command retains its scoped cleanup fallback.
- Updated README.md and README_RO.md to describe the current 0.20.0 audio architecture: 35 ms PCM periods, 4.0 s jitter buffer, 2.5 s initial prebuffer, 2.0 s rebuffer threshold, 1.4 s remote prefill, 0.30 s initial-cohort grace, periodic receiver resync disabled, and continuous adaptive group correction up to +/-0.8%.
- Documented the companion M1S YouTube Cast Receiver 1.0.1 continuous-session model: the integration treats YT/YTM as one ordinary continuous audio stream and does not own per-track EOF, queue or Next logic.

## 0.10.32 - Clean group source switching

- Group source changes now issue the remote group STOP before FFmpeg/TCP teardown, matching the clean explicit-STOP ordering.
- Prevents buffered fragments from the previous source from draining/repeating during transitions such as YT/YTM -> radio.
- Avoids a duplicate remote STOP during the same controlled source switch.
- Adaptive continuous sync logic is unchanged from 0.10.31.

## 0.10.31 - Adaptive continuous group sync

- Replaces disruptive periodic receiver resync with continuous per-hub micro-resampling.
- Uses live ALSA delay feedback to accelerate a lagging hub or slow an early hub without STOP/reconnect.
- PI-style controller keeps small long-term clock differences compensated after alignment.
- Maximum correction is limited to +/-0.8%; corrections are slewed to avoid audible jumps.
- Preserves the clean group STOP behaviour from 0.10.30.

## 0.10.28 - 2026-09-01

- Adauga trigger-ele de buton 6x, 7x, 8x, 9x si 10x.
- Adauga evenimentele de apasare lunga hold_start, hold_repeat si hold_release.
- Pastreaza compatibilitatea cu payloadul vechi hold.

## v0.10.27 - Clean media stop

- Change only explicit media STOP behavior.
- Stop the exact hub-side M1S `aplay`/`nc` receiver before local FFmpeg/TCP teardown, preventing already-buffered PCM from repeating after Stop or seek.
- Apply the same clean-stop ordering to individual playback (port 12346) and group playback (port 12347).
- No changes to PCM format, buffering, synchronization, volume, mute, playback start, recovery, Zigbee, or any other integration behavior.
- README / README_RO now link the optional M1S YouTube Cast Receiver add-on repository.

## v0.10.26 - Per-hub group mute

- Keep the v0.10.25 Radio Browser title and offline red marker fixes unchanged.
- Let each individual media player's existing mute control silence that same hub while it is playing as a group member.
- Keep the group media player's mute as a global group mute for all hubs.
- Expose `muted_hubs` on the group media player attributes for diagnostics.

## v0.10.25 - Offline visual marker

- Keep the v0.10.24 Radio Browser title fixes unchanged.
- Change the offline visual label from `(Indisponibil)` to `(🔴 Indisponibil)` for the config entry and device name.
- Remove either the new or old offline suffix automatically when the hub comes back online.

## v0.10.24 - Group radio title and offline label

- Keep the v0.10.22 availability watchdog behavior unchanged.
- Resolve the media-source title for group playback when Home Assistant does not pass `extra.title`, so the group media player reports the radio station name instead of the generic `M1S group stream` when the Radio Browser source exposes a title.
- Resolve the same Radio Browser UUID title for individual M1S media players when Home Assistant does not pass `extra.title`.
- Treat Home Assistant's generic `Radio Browser` source label as a non-title, then continue resolving the real station name by UUID.
- Keep `M1S group stream` for the group player and `Radio stream` for individual players only as final fallbacks when no station title is available.
- Mark the config entry and device name with `(Indisponibil)` while the hub is offline, and remove the suffix automatically when it recovers.

## v0.10.22 - Availability watchdog fix

- Replaced listener-dependent coordinator polling with a permanent 5-second availability watchdog.
- A hub powered on after Home Assistant is already running is rediscovered automatically; no integration Reload is required.
- A hub powered off is marked unavailable automatically on the next watchdog probe.
- Hub availability now follows the Telnet/Linux shell, not JN5189 GPIO33 state, so cold-boot UART settling cannot keep the whole device falsely offline.
- The watchdog survives failed refreshes and continues retrying indefinitely.
- The watchdog is explicitly cancelled on config-entry unload/reload.
- Added one transition log when a hub goes offline and one when it recovers; no per-poll log spam.
- Audio/PCM/group timing logic is unchanged.

## v0.10.21 - Hub availability and reconnect recovery

- Allow the config entry and its entities to load while a hub is powered off; the integration no longer depends on Home Assistant setup-retry backoff to discover a hub powered on later.
- Retry coordinator health checks every 5 seconds while offline, then return automatically to the normal 15-second interval after recovery.
- Make the health check use short command/connect timeouts so a removed hub is declared offline promptly instead of waiting on the normal Telnet command timeout.
- Report reconnect immediately; the 10-second boot-ring cleanup now runs separately and no longer delays entity availability.
- Tie sound buttons, the physical-button event and the media-group membership switch to coordinator availability.
- Add a Hub Connectivity binary sensor that remains readable and explicitly shows Connected/Disconnected.
- Avoid blocking offline platform setup on sound-list and diagnostic-sensor Telnet calls; refresh those diagnostics after the hub reconnects.
- Audio transport, PCM timing, volume, group playout and sound-priority behavior are unchanged.

## v0.10.17 - Stable buffered group playout and aligned late join

- Reworks only the shared M1S group transport; the individual media-player transport and the v0.10.16 individual/group handoff remain unchanged.
- Aligns group PCM chunks to the M1S ALSA period: 35 ms / 1120 frames at 32 kHz mono S32_LE.
- Adds a 4.0 s shared HA-side jitter buffer, 2.5 s startup prebuffer, 2.0 s rebuffer threshold and 1.4 s remote receiver prefill, matching the proven individual-player stability model.
- Preserves the common playout clock through ordinary HA/network stalls and catches up from buffered PCM instead of rebasing after short scheduling delays.
- Detects hub-side ALSA underrun/stale state per member and rebuilds only the affected group receiver; one hub no longer forces healthy peers to restart.
- Late-joining hubs are primed from the recent shared PCM history, catch up to the live sequence while existing hubs continue uninterrupted, and are admitted to live fanout atomically at the same timeline boundary. This avoids joining one receiver roughly one buffer-length behind and producing audible echo.
- Initial group members receive the same real PCM prefill concurrently before the common 35 ms playout clock starts.
- Keeps the v0.10.16 scoped ownership transfer between port 12346 (individual) and port 12347 (group).

## v0.10.16 - Explicit individual/group receiver handoff

- When a hub is enabled for the M1S media group, suspend only that hub's individual player and stop its scoped receiver on port 12346 before the group receiver starts on port 12347.
- Preserve the individual player's remembered source and playback intent while the hub belongs to the group.
- When the hub is removed from the group, stop its group receiver first and resume the remembered individual source when it had been playing before the handoff.
- Keep integration sounds at the highest priority and leave all single-player buffering, playout, TCP recovery, volume, FFmpeg/aplay priorities, and sound-player behavior unchanged.

## v0.10.10 - Sound cleanup and upload timeout fixes

- Remove stale sound play buttons from the Home Assistant entity registry after a successful hub sound-list refresh or integration reload.
- Keep fallback sound buttons when the hub sound list cannot be read, without pruning registry entries on a transient hub/listing failure.
- Give WAV upload steps dedicated longer Telnet timeouts for listener setup, final size/MD5 verification, base64 fallback and cleanup.
- Shorten single-player TCP recovery resync from about 500 ms drop + 500 ms silence to about 140 ms drop + 140 ms silence.
- Keep v0.10.9 ALSA health-check behavior: running ALSA anomalies are observed, not rebuilt.
- No volume changes and no sound-priority changes. FFmpeg nice -5 and aplay nice -3 remain unchanged.
- `media_group.py`, `sound_player.py`, and `number.py` are unchanged from v0.10.9.

## v0.10.9 - Soft ALSA health diagnostics

- Stop rebuilding the single-player receiver from ALSA health-check anomalies while ALSA still reports `RUNNING` or `PREPARED`.
- Keep ALSA health anomalies as rate-limited diagnostics only; real TCP writer failures and FFmpeg/PCM exits still trigger recovery.
- Reduce the single-player receiver health probe from 5 seconds to 30 seconds to avoid unnecessary telnet/proc churn during playback.
- No volume changes and no sound-priority changes. FFmpeg nice -5 and aplay nice -3 remain unchanged.
- `media_group.py`, `sound_player.py`, and `number.py` are unchanged from v0.10.8/v0.10.6.

## v0.10.8 - Playback event trace diagnostics

- Add WARNING-level diagnostics for single-player playback recovery events:
  receiver start, request superseded, receiver fault, receiver recovered, receiver resumed, FFmpeg/PCM ended unexpectedly and watchdog restarting.
- Remove the previous noisy volume-command tracing; volume behavior is unchanged from v0.10.6/v0.10.0.
- No audio/playback behavior changes: gain path, buffer, receiver policy, FFmpeg nice -5 and aplay nice -3 remain unchanged.
- `media_group.py` and `sound_player.py` are unchanged from v0.10.6.

## v0.10.6 - v0.10.0 exact volume path

- Restore the individual media-player main volume and Fine Volume Trim code path to match v0.10.0 exactly.
- Restore the v0.10.0 volume diagnostics shape: no separate applied/target fine-trim gain attributes.
- Keep Fine Volume Trim range at `-2.00..+1.00%`, as in v0.10.0.
- Keep the v0.10.4 ALSA-only stale receiver rebuild policy, 35 ms PCM pacing, 2 s hub buffer request, and scoped receiver cleanup.
- Preserve FFmpeg nice -5 / hub aplay nice -3. No sound-priority changes.
- `number.py`, `media_group.py`, and `sound_player.py` behavior is unchanged from v0.10.0.

## v0.10.5 - Legacy live volume gain

- Restore the pre-v0.10.1 live gain path used by v0.9.9/v0.10.0.
- Apply the main media-player volume and Fine Volume Trim directly through the same effective gain calculation sampled on every PCM chunk.
- Remove the separate fine-trim applied/debounce gain state from the individual media player path.
- Keep the v0.10.4 ALSA-only stale receiver rebuild policy, 35 ms PCM pacing, 2 s hub buffer request, and scoped receiver cleanup.
- Preserve FFmpeg nice -5 / hub aplay nice -3. No sound-priority changes.
- `media_group.py` and `sound_player.py` behavior is unchanged from v0.10.0.

## v0.10.4 - ALSA-only stale rebuild

- Fix v0.10.3 over-recovery: TCP `FIN_WAIT`/`TIME_WAIT` entries can be old socket residue while ALSA is still healthy.
- Keep TCP stale state as diagnostics only; it no longer triggers a receiver rebuild by itself.
- Rebuild the single-player receiver during playback only when ALSA is clearly unhealthy: large negative delay or availability above the real hardware buffer.
- Keep the v0.10.2/v0.10.3 35 ms PCM pacing, 2 s hub buffer request, fast main volume, filtered Fine Volume Trim, and scoped receiver cleanup.
- Preserve FFmpeg nice -5 / hub aplay nice -3. No sound-priority changes.
- `media_group.py` and `sound_player.py` behavior is unchanged from v0.10.0.

## v0.10.3 - Stale receiver rebuild

- Detect a stale single-player hub receiver during playback, not only after TCP writer failure.
- Treat TCP `FIN_WAIT`/`CLOSE_WAIT` without an active `ESTABLISHED` stream as a broken receiver and rebuild it in place.
- Treat large negative ALSA delay or excessive ALSA availability as an underrun/stale receiver signal and rebuild it in place.
- Keep the v0.10.2 35 ms PCM pacing, 2 s hub buffer request, fast main volume, filtered Fine Volume Trim, and scoped receiver cleanup.
- Preserve FFmpeg nice -5 / hub aplay nice -3. No sound-priority changes.
- `media_group.py` and `sound_player.py` behavior is unchanged from v0.10.0.

## v0.10.2 - Stable playback recovery

- Pace single-player PCM in 35 ms chunks, matching the observed M1S ALSA period size (`period_size=1120` at 32 kHz).
- Set single-player hub `aplay` period request to 35 ms while keeping the 2 s buffer request.
- Keep the main Home Assistant volume slider immediate with the normal 40 ms anti-click ramp.
- Filter only `Fine Volume Trim`: 150 ms debounce and 200 ms ramp.
- On single TCP writer/backpressure fault, rebuild only the hub receiver, drop up to 500 ms of stale queued PCM, send 500 ms of silence cushion, and continue the same FFmpeg stream.
- Keep `Fine Volume Trim` at `-2.00..+1.00%` and preserve FFmpeg nice -5 / hub aplay nice -3.
- `media_group.py` and `sound_player.py` behavior is unchanged from v0.10.0.

## v0.10.1 - Fine trim debounce and clean TCP recovery

- Protect the single-player live PCM gain path from rapid `Fine Volume Trim` slider changes.
- Keep the main Home Assistant volume slider immediate while coalescing only Fine Volume Trim requests for 150 ms.
- Keep the main-volume anti-click ramp at 40 ms and apply Fine Volume Trim changes with a smoother 200 ms ramp.
- Pace single-player PCM in 35 ms chunks, matching the observed M1S ALSA period size (`period_size=1120` at 32 kHz).
- On a single TCP writer/backpressure fault, rebuild only the hub receiver, drop up to 500 ms of stale queued PCM, send 500 ms of silence cushion, and continue the same FFmpeg stream.
- Skip replaying the failed PCM chunk after recovery, to avoid carrying a distorted transition into the new receiver.
- Keep `Fine Volume Trim` at `-2.00..+1.00%`, keep the 2 s hub `aplay` buffer request, and preserve FFmpeg nice -5 / hub aplay nice -3.
- `media_group.py` and `sound_player.py` behavior is unchanged from v0.10.0.

## v0.10.0 - Fine trim negative range

- Extend the individual radio Fine Volume Trim range from `-1.00..+1.00%` to `-2.00..+1.00%`.
- Keep the trim step at `0.01%` and preserve gain clamping so effective PCM gain never goes below silence or above 100%.
- Keep the v0.9.9 2 s hub `aplay` buffer and quiet TCP self-heal behavior.
- Preserve the existing moderate priorities: FFmpeg nice -5 and hub aplay nice -3. No sound-priority changes.
- Sound-player transport is unchanged.

## v0.9.9 - Quiet TCP self-heal and 2s hub buffer

- Increase the single and group hub `aplay` buffer request from 500 ms to 2000 ms while keeping the 50 ms period time.
- Keep the HA-side single-player buffer at 4.0 s, with 2.5 s prebuffer and 2.0 s rebuffer threshold.
- Lower successful single TCP self-heal teardown noise: TCP recovery writer-close issues are debug, normal rebuild attempts are info, and warnings are reserved for recovery bursts/failures.
- Preserve the existing moderate priorities: FFmpeg nice -5 and hub aplay nice -3. No sound-priority changes.
- Sound-player transport is unchanged.

## v0.9.8 - Single TCP self-heal

- Add immediate single-player TCP receiver recovery for `writer.drain()` backpressure.
- On TCP backpressure, rebuild only the hub receiver on port 12346, reconnect the HA writer, send a short silence cushion, and continue the existing FFmpeg stream.
- Reduce the single TCP drain timeout to 1.0 s so receiver recovery starts before the watchdog-sized interruption.
- Keep the v0.9.7 4.0 s HA buffer, 2.5 s prebuffer, 2.0 s rebuffer threshold, and 500 ms `aplay` request.
- Add diagnostics for TCP self-heal status and recovery event counts.
- Sound-player transport and hub sound priority are unchanged.

## v0.9.7 - Single 4s buffer and hub aplay cushion

- Increase the single-player HA-side jitter buffer to 4.0 s, with 2.5 s prebuffer and 2.0 s rebuffer resume threshold.
- Add explicit 500 ms `aplay` buffer and 50 ms period time for single and group hub receivers to reduce ALSA underruns.
- On single TCP writer failure, switch the FFmpeg stdout producer to discard/drain mode before terminate/kill so it cannot remain blocked in the PCM queue.
- Keep the v0.9.6 group drain/reap behavior.
- Sound-player transport and hub sound priority are unchanged.

## v0.9.6 - Single 2s buffer and group drain reap

- Increase the single-player HA-side jitter buffer to 2.0 s, with 1.5 s prebuffer and 1.0 s rebuffer resume threshold.
- Add single-player rebuffer mode so a depleted buffer sends controlled silence until enough PCM is available, instead of alternating broken audio and silence.
- Keep the single FFmpeg stdout producer active during watcher_exception teardown so subprocess pipes drain before reap.
- Group Stop now invalidates the timeline but lets FFmpeg stdout/stderr readers drain and discard until EOF before final reap.
- Group broadcaster no longer fans out PCM after Stop while it drains the old FFmpeg process.
- Sound-player transport and hub sound priority are unchanged.

## v0.9.5 - Single detached drain reap

- Fix intentional single-player Stop teardown after v0.9.4 by treating detached sessions as normal watcher exits.
- Producer keeps draining FFmpeg stdout after Stop and discards PCM instead of stopping reads and leaving subprocess pipes blocked.
- Stop remains non-blocking: one background escalator may terminate/kill, while the watcher remains the only code path that awaits/reaps FFmpeg.
- Detached watcher ignores playout/socket exceptions and does not enter watcher_exception recovery.
- Group and priority-sound transports are unchanged.

## v0.9.4 - Single async FFmpeg reap

- Fix repeated Stop/Play `FFmpeg terminate timeout` / `did not reap after kill` warnings.
- Stop detaches the old single-player session immediately instead of cancelling its watcher and waiting on the same subprocess.
- The original watcher remains the sole FFmpeg reaper; a background escalator may terminate/kill a stale process but never calls `process.wait()`.
- Old watcher state remains identity/generation guarded and cannot overwrite a newer Play session.
- Group and priority-sound transports are unchanged.

# v0.9.3 - SINGLE STOP/PLAY RECOVERY

- Fix single-player Stop -> Play lockups by making local transport teardown hard-bounded.
- TCP writer close now has a 0.50 s hard bound; a stuck close is aborted instead of holding the media-player lock indefinitely.
- FFmpeg watcher cancellation and terminate/kill are bounded so an old session cannot block a new Play forever.
- User Stop no longer performs synchronous Telnet receiver cleanup while holding the transport lock. Closing the single TCP stream lets hub-side nc reach EOF, and every subsequent REMOTE_START_COMMAND still begins with the exact PID/port-scoped cleanup for port 12346.
- Added explicit STOP, writer-close timeout, transport-abort and teardown diagnostics.
- Retains the v0.9.2 0.8 s jitter buffer, 0.6 s prebuffer, live volume behavior and moderate FFmpeg/aplay priorities.
- Sound transport and media-group code are unchanged byte-for-byte from v0.9.2.

# v0.9.2 - SINGLE STABLE BUFFER

- Single player: replace the ultra-small v0.9.1 path with a bounded 0.8 s HA-side PCM jitter buffer and 0.6 s prebuffer.
- Volume/mute gain is applied when PCM leaves the jitter buffer, so the cushion does not itself add volume-control lag.
- FFmpeg may refill the bounded buffer after short stalls; the consumer remains the only real-time playout clock.
- Short queue starvation is bridged with silence to keep hub-side aplay alive instead of causing an ALSA underrun; a true PCM stall beyond 5 s still triggers recovery.
- Single TCP write/socket buffering is capped to keep audible volume response under about one second.
- Preserve the proven moderate priorities only: FFmpeg nice -5 and hub aplay nice -3. No realtime scheduler, no extra priority for nc/Zigbee processes, no broad process kills.
- Sound transport and media-group code are unchanged from v0.9.1.

# v0.9.1 — single-player low-latency live volume

- Keeps v0.9.0 latest-request-wins single-player recovery and the v0.6.3 priority-sound transport.
- Adds FFmpeg real-time input pacing (`-re`) for single playback so finite media cannot run several seconds ahead into TCP/FIFO buffers.
- Bounds the single-player asyncio/TCP send buffering to a few 20 ms PCM frames.
- Paces outgoing single-player PCM on Home Assistant's monotonic clock and rebases after event-loop stalls instead of sending catch-up bursts.
- Live volume, Fine Volume Trim and mute remain software PCM gain changes and do not restart FFmpeg, TCP, `nc` or `aplay`.
- Group transport and priority sound transport are unchanged from v0.9.0.

# v0.6.0 TEST — clocked multi-room group transport

- Reworked the M1S Media Group around a single Home Assistant monotonic playout clock.
- Initial playback uses a bounded startup cohort instead of waiting for every selected hub.
- All ready hubs receive a common scheduled silence pre-roll before source audio; source samples are no longer discarded for startup synchronization.
- Late hubs join on a future common clock boundary after a short silent lead-in.
- FFmpeg pipe bursts are paced into 20 ms frames by the HA playout clock; FFmpeg `-re` is no longer the synchronization mechanism.
- A slow/offline receiver is isolated without stopping FFmpeg or healthy hubs.
- Per-member reconnect uses short stabilization plus exponential retry backoff.
- TCP/asyncio write buffering is bounded so stalled receivers are detected before seconds of audio accumulate.
- Legacy member-triggered full group resynchronisation is disabled; global restart is reserved for source/FFmpeg health failure or explicit user Play/Reset.
- Existing group hard-reset/OFF path remains scoped to port 12347 and does not touch individual 12346 or Zigbee 1886.

# v0.5.15 TEST - Fast group start / slow-member isolation

- Group Play starts as soon as the first selected hub receiver is ready instead of waiting for every hub.
- Slow or stuck hub preparation continues in background and joins on a future shared PCM sequence.
- Group start/stop Telnet commands, TCP connect, writer close and task cancellation are bounded by explicit timeouts.
- Queue overflow keeps the v0.5.14 isolation policy: only the slow member is detached; healthy hubs are not full-resynchronised.
- Periodic receiver resync remains disabled.
- Keeps the v0.5.14 group-only hard reset / OFF recovery path.

## 0.5.14 TEST

- Added `aqara_m1s_zigbee_router.reset_media_group` for group-only recovery without restarting Home Assistant.
- Group STOP now falls back to a hard transport reset if normal shutdown wedges.
- Group OFF performs an immediate hard group-only reset.
- A full resynchronisation that hangs for 35 seconds is aborted and the group is returned to idle instead of spinning indefinitely.
- Hard reset only targets group FFmpeg/tasks/queues/sockets and hub port 12347; individual audio 12346 and Zigbee UART 1886 are untouched.

# v0.5.13 TEST

- Added periodic 10-minute receiver-only drift guard for long-running M1S Media Group playback.
- The guard pauses the shared PCM broadcaster at a 20 ms boundary, rebuilds active hub `nc`/`aplay` receivers, reapplies the 1.5 s common silent lead-in, and resumes the same FFmpeg process.
- Periodic drift correction therefore preserves finite-media position instead of restarting the source from the beginning.
- Existing full-resync recovery paths remain for persistent lag, queue overflow, PCM stall and member rejoin.
- Retains v0.5.11 WAV/ZIP batch upload (up to 64 WAV files) and multi-delete.
- TEST status retained pending long-run physical observation.

# Changelog


## 0.37.6 TEST - 2026-10-08

- Coordinator-only profile: connectivity and four read-only Linux diagnostics.
- Configure menu reduced to network address and Wi-Fi change for Coordinators.
- No Coordinator media/sound/group runtime or auxiliary MQTT subscription/sync.
- Retire former per-Coordinator controls and stale telemetry entities; keep Router and shared-group IDs.
- Block legacy WAV/media actions and physical-button triggers for Coordinators.
- Preserve confirmed Coordinator role when its runtime cannot be read.
- Router audio transport, fine volume, group synchronization and WAV implementation unchanged.
- No firmware write, hub service change, restart or automatic deployment.

## 0.5.11 - test

- Configure → Delete WAV now uses Home Assistant's native multi-select selector, so multiple managed WAV files can be selected and deleted in one operation
- Home Assistant's native FileSelector still returns a single uploaded file; Configure therefore keeps a single file picker but now accepts either one WAV or one ZIP batch
- a ZIP batch may contain up to 64 WAV files, with the existing 20 MiB limit per WAV and a 100 MiB total batch/archive safety limit
- ZIP processing is in-memory, ignores non-WAV entries, rejects encrypted archives and duplicate WAV basenames, and never extracts paths onto the Home Assistant filesystem
- all v0.5.10 audio synchronization, watchdog, TCP backpressure and Fine Volume Trim behavior is retained unchanged

## 0.5.10 - test

- fixed false full-group resynchronisations caused by a single 120 ms queue spike
- the 120 ms member-lag threshold must now persist continuously for 1.0 second before a full resync is requested
- lag detection is suppressed for the first 8 seconds after every group stream start/resync so normal receiver startup cannot trigger another resync
- a completely full 250 ms member queue still forces an immediate full-group resync because synchronization is already lost
- group TCP writer drain timeout increased from 1.0 s to 2.0 s to tolerate brief LAN scheduling/backpressure spikes without hiding real stalls
- group watchdog restart logs now include the last recorded failure reason
- individual media-player TCP writer drain timeout increased from 1.0 s to 2.0 s
- an individual writer timeout is now classified explicitly as `tcp_pcm_backpressure` instead of the misleading generic `hub_audio`; remote audio snapshots are still captured
- retains the v0.5.9 Fine Volume Trim behavior unchanged

## 0.5.9 - test

- added a separate **Fine Volume Trim** slider to every individual media player
- trim range is `-1.00%` to `+1.00%` in `0.01%` steps and is applied as absolute percentage points after the main 0.1%-step player volume
- example: main volume `6.0%` plus trim `+0.27%` produces `6.27%` effective PCM gain
- fine trim uses the existing interruption-free live S32_LE PCM gain path; changing it does not restart FFmpeg, TCP, `nc` or `aplay`
- main volume `0%` remains hard silence even with a positive trim; mute also remains hard silence
- the old pre-v0.5.6 absolute fine-volume entity is not reused; v0.5.9 creates a new `*_radio_fine_trim` entity to avoid semantic/state collisions
- retains all v0.5.8 group resynchronization and PCM-progress watchdog changes unchanged

## 0.5.8 - test

- group synchronization now has priority over uninterrupted playback: a recovered or lagging hub causes a controlled full-group restart instead of being allowed to continue with a permanent offset
- reduced the per-hub PCM queue ceiling from 1.0 s to 0.25 s and added a 120 ms lag threshold that requests full resynchronisation
- the broadcaster yields after every 20 ms PCM chunk so writer tasks can drain in real time even when FFmpeg stdout arrives in larger bursts
- a hub that returns online is allowed an 8-second stabilization window before it participates in the next full-group synchronization
- added a PCM-progress health watchdog: if FFmpeg remains alive but no PCM arrives for 12 seconds, the complete group is restarted automatically
- the 30-second stable-watch now clears watchdog failures only when PCM is actually flowing and at least one group receiver is active
- added diagnostics for PCM age, per-member queue depth, resync threshold and synchronization policy

## 0.5.7

- added **Change Wi-Fi network** to the integration Configure menu
- the Wi-Fi password is masked in the Home Assistant form and is not stored in config-entry data or options
- the integration stages the candidate only on the hub and delegates validation/rollback to the optional sanitized Wi-Fi recovery module
- hardened candidate validation by clearing a stale interface IPv4 before the new connection attempt, preventing an old address from being mistaken for success
- renamed the Configure menu from sound-only management to general Aqara M1S management
- added Romanian/English documentation links and documented the safe Wi-Fi change workflow

## 0.5.6

- moved every individual media player to the same interruption-free live PCM software-gain model already used by the group
- changed the native individual and group media-player volume step from 0.2% to 0.1% across 0-100%
- removed the separate individual and group fine-volume Number entities; the native media-player slider is now the only stream-volume control
- added a 40 ms software gain ramp for volume and mute changes to reduce clicks without restarting FFmpeg, TCP, `nc` or `aplay`
- gave FFmpeg a best-effort moderate CPU priority (`nice -5`) in Home Assistant and `aplay` a smaller best-effort priority (`nice -3`) on each hub
- priority changes use normal Linux niceness only; they never use realtime scheduling, terminate other processes, or fail playback when the OS refuses the requested priority


## 0.5.5

- removed all FFmpeg and receiver restarts caused by M1S media-group volume or mute changes
- moved group gain control into the existing Home Assistant PCM broadcast loop
- each new volume value is applied to the next common 20 ms S32_LE chunk while preserving the same FFmpeg process, TCP sessions, queues and synchronization timeline
- retained the 0.2% volume scale and full-group resynchronisation when a hub actually rejoins
- added diagnostics: `volume_apply_mode: live_pcm_software_gain` and `volume_stream_restart: false`

## 0.5.4

- changed M1S media-group volume handling to debounce slider updates
- intermediate slider positions now only update the pending Home Assistant state
- the shared FFmpeg timeline restarts once, 0.8 seconds after the last volume call
- added group diagnostics: `volume_apply_mode`, `volume_settle_seconds`, `volume_apply_pending`, `applied_volume_level`, and `applied_is_volume_muted`
- retained the 0.2% volume scale and full-group resynchronisation behavior

## 0.5.3

- changed late/recovered group-member handling from live insertion to a full group restart
- when a selected online hub returns while the group is playing, all group receivers and the single shared FFmpeg process are restarted together
- retained removal of an offline or individually claimed hub without interrupting the remaining group
- added a 30-second retry guard after a failed receiver preparation to prevent repeated rapid full-group interruptions
- added group diagnostics: `rejoin_sync_mode`, `full_resync_count`, `last_full_resync_reason`, and `full_resync_retry_seconds`

## 0.5.2

- changed individual and group media-player volume normalization to one uniform 0.2% step across 0-100%
- changed volume up/down actions to 0.2% per press for individual and group players
- expanded the precise individual and group number sliders to 0-100% with a 0.2% step
- retained the precise number sliders because Home Assistant documents `volume_step` for volume up/down actions, not as a guarantee for every frontend slider drag

## 0.5.1

- fix Home Assistant platform forwarding by using explicit platform names
- no audio, synchronization, watchdog or entity behavior changes

## 0.5.0 - test

- Rebuilt from the clean v0.3.7 integration.
- Preserved all individual media players, fine volume and automatic recovery.
- Fixed the undefined delayed-resume watchdog failure variable.
- Added one shared-timeline media group with a single FFmpeg PCM source.
- Added 20 ms sequence framing and a 1.5 s common silent synchronization gate.
- Added late-member synchronization at a future shared sequence.
- Added per-hub skip/retry without stopping the rest of the group.
- Added strict individual-player priority and dedicated group resources on TCP 12347.
- Added per-hub group membership switches and group fine volume.
- Added physical-button event entity and six MQTT device triggers.

## 0.1.0

- New integration domain: `aqara_m1s_zigbee_router`.
- Direct JN5189 RGB UART control using `A5 R G B checksum`.
- Shared 15-second hub availability coordinator.
- Light, radio, volume and sensors become unavailable when the hub is offline.
- Sound buttons intentionally remain visible while offline.
- v0.5.9 radio pipeline retained, including PID-scoped forced cleanup.
- v0.5.9 FFmpeg sound pipeline retained for fine volume and no LED side effect.
- Multi-hub action routing corrected by hub IP.
- WAV upload, deletion and sound-list refresh actions added.
- WAV upload validates PCM, mono, 32000 Hz and signed 32-bit samples.
- Upload paths are restricted to `/data/musics` and files to 20 MiB.
- Stock-firmware Telnet preparation sequence documented as `5-2-2-2-2-2-2`.
- Local Home Assistant brand icon included in 256 px and 512 px variants.

## 0.9.0 - Single audio latest-request-wins recovery
- Based on the known-good v0.6.3 audio-priority transport.
- Rapid single-player track changes now invalidate older queued starts; only the latest request may start port 12346.
- Priority sounds immediately invalidate queued single-audio starts before waiting for the transport lock.
- Superseded starts clean only the dedicated single receiver/FIFO and never use broad `nc` process-kill logic.
- Added generation/supersede logging and diagnostics while keeping the sound transport unchanged.
## 0.37.25 - Rejoin MQTT IO handover

- Rejoin now detects MQTT IO from the hub itself, even when the Home Assistant
  confirmation flag is stale or false.
- MQTT IO enters UART maintenance before the JN5189 rejoin frame is sent and
  resumes in the existing `finally` path after success, timeout or error.
- A failed maintenance handover stops before sending the rejoin command.

