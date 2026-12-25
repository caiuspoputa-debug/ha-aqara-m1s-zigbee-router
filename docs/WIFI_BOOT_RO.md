# Aqara M1S 0.37.47 · Test Wi-Fi la pornire pentru Only Coordinator

Versiunea pornește din 0.37.46. Noua opțiune este disponibilă pentru coordonatorul dedicat. Pentru un router, sau când opțiunea rămâne debifată și câmpul IP este gol, se păstrează schimbarea Wi-Fi în timpul funcționării. Nicio instalare nu declanșează singură schimbarea Wi-Fi.

## Utilizare la o probă ulterioară

În opțiunile coordonatorului, la **Schimbă rețeaua Wi-Fi**, se completează un SSID diferit și parola WPA2, se bifează **Test la pornire** și se scrie adresa IPv4 a noului router, de exemplu `192.168.1.1`. Rețeaua țintă trebuie să ofere DHCP pe 2,4 GHz cu mască /24. Ambele rețele trebuie să rămână active. Routerul trebuie să răspundă la ping local. Testul funcționează fără internet.

Confirmarea din formular autorizează o repornire a hubului. Aceasta întrerupe legătura Zigbee2MQTT. Nu se face rejoin și nu se rescrie firmware-ul Zigbee. Dacă mutarea reușește, hubul rămâne pe DHCP, iar adresa se identifică în router după MAC. Home Assistant trebuie să aibă acces la noua rețea și adresa trebuie actualizată în intrarea existentă și în Zigbee2MQTT. Rezultatul final se stabilește local pe hub.

## Fereastra cu rezultatul

Home Assistant așteaptă aproximativ șase minute și verifică adresa configurată la intervale de opt secunde. Afișează rezultatul imediat ce primește confirmarea de la același MAC pentru aceeași încercare. Dacă hubul a revenit, fereastra arată motivul observat și IP-ul la care răspunde. De exemplu, lipsa asocierii Wi-Fi poate avea mai multe cauze. Mesajul nu presupune că parola e greșită.

Dacă legătura rămâne întreruptă, apare „Rezultat neconfirmat”. Aceasta se poate întâmpla și după o mutare reușită pe o rețea la care Home Assistant nu are acces. Verifică noua adresă în lista DHCP după MAC înainte de orice nouă încercare.

Dacă închizi fereastra de configurare, proba de pe hub continuă. După reconectare, inclusiv după actualizarea adresei în intrarea existentă, deschide **Configurare → Ultimul test Wi-Fi la pornire**. Opțiunea doar citește raportul disponibil. O schimbare ulterioară a rețelei poate invalida raportul vechi.

## Ce se întâmplă la o întrerupere

| Moment | Rezultat la următoarea alimentare |
|---|---|
| Înainte să fie salvată autorizația de pornire | Se păstrează sau se restaurează configurația veche. |
| După salvarea autorizației, înainte ca pornirea de probă să o consume | Următoarea pornire este unica încercare permisă. O întrerupere în această fereastră nu poate fi distinsă de repornirea solicitată. |
| În timpul aplicării profilului, al verificării sau înainte de confirmarea definitivă | Se restaurează profilul vechi și întregul fișier de configurare IP. |
| În timpul restaurării | Copia rămâne protejată. La pornirea următoare restaurarea este reluată. |
| După confirmarea definitivă | Se păstrează profilul nou. |

Dacă vechea adresă era statică, hubul reaplică IP-ul anterior, masca, gateway-ul și DNS-urile prin managerul de rețea existent. Dacă era DHCP, se restabilește modul DHCP. Serverul decide adresa. Restaurarea necesită stocarea persistentă funcțională, rularea scriptului de pornire și disponibilitatea vechii rețele.

## Protecții

- Transferul se face în pachete de maximum șapte linii. Se verifică fiecare pachet și scriptul reasamblat. Doar transferul în memorie poate fi retransmis. Cererea de pornire nu se repetă automat dacă se pierde răspunsul.
- Se verifică identitatea hubului, rolul dedicat, programul de rețea compatibil, spațiul liber, profilul vechi și accesul la router. Se salvează și se verifică profilul și configurația IP înainte de autorizare.
- La pornire se consumă autorizația și se sincronizează stocarea înainte de schimbări. Un proces separat trebuie să confirme pornirea înainte de pregătirea DHCP și a proprietăților Wi-Fi. Serviciul nativ Aqara pornește ulterior cu profilul de probă.
- Verificările includ SSID-ul asociat, starea COMPLETED, MAC-ul, o adresă nouă utilizabilă, gateway-ul așteptat, răspunsul la ping, modul DHCP, profilul activ și portul Telnet 23 în ascultare. Ascultarea locală nu confirmă accesibilitatea de pe alt calculator.
- Sunt permise până la 45 de încercări cu pauze de două secunde, la care se adaugă durata comenzilor. După detectarea conexiunii se cer încă trei probe la intervale de cinci secunde cu aceeași adresă, apoi o ultimă verificare la salvare.
- La eșecul validării, se restaurează vechea configurație și se solicită o singură repornire de recuperare. Ramura de recuperare de la pornire nu solicită reporniri. Copia se dezarmează doar după verificarea scrierilor.
- În timpul încercării, hubul păstrează local datele Wi-Fi necesare pornirii și restaurării, cu acces restrâns. Home Assistant nu le salvează în configurația integrării. Fișierul `/data/m1s_network/wifi-rescue-v1/last_boot_trial` păstrează identificatorul încercării și un cod de etapă sau de eșec fără datele de conectare. Exemplele includ `rollback_association`, `rollback_lease`, `rollback_gateway`, `rollback_telnet` și `confirmed`. La o întrerupere bruscă poate rămâne ultimul cod scris înainte de pană.

## Limitele testării

Testele rulează în directoare temporare cu stație Wi-Fi, procese Aqara, interfață, repornire și întreruperi simulate. Cazurile de pierdere a alimentării elimină starea volatilă și reexecută scriptul de pornire folosind doar fișierele persistente. Testele nu verifică fizic memoria flash, alimentarea, ordinea reală de pornire a firmware-ului sau asocierea radio la routerul țintă.

Pe Linux cu Python și paho-mqtt 2.x disponibile, suita se rulează din rădăcina surselor cu `python3 -B -m unittest discover -s tests -v`. Pentru testele noi de pornire se poate folosi `python3 -B -m unittest discover -s tests -p test_wifi_boot_trial.py -v`. Testele POSIX pornesc și procesele independente de pregătire și verificare într-un mediu simulat. Testele de diagnostic și de MQTT folosesc un interval inițial reproductibil și un fișier de test executabil pe Linux.
