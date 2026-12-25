# Schimbarea Wi-Fi pe M1S · 0.37.46

Transferul Telnet a fost verificat pe un hub fizic folosind date fictive în memoria sesiunii. Schimbarea rețelei și pierderea alimentării au fost simulate local. Conectarea folosește clientul nativ Aqara. O repornire a procesului Wi-Fi poate reutiliza ID-ul 0 pentru altă rețea, de aceea identificarea se face după SSID-ul asociat efectiv.

Înainte de deconectare se verifică scriptul DHCP. Pentru firmware-ul testat, `udhcpc` primește explicit calea `/etc/udhcp/simple.script` după verificarea fișierului. Pe un sistem cu altă versiune se poate folosi `/usr/share/udhcpc/default.script` dacă există, este executabil și trece verificarea de sintaxă. În lipsa unui script compatibil, proba este blocată și Home Assistant afișează motivul.

## Înainte de schimbare

- Păstrează pornite rețeaua veche și cea nouă. Notează adresa veche și MAC-ul hubului.
- Folosește o intrare existentă cu MAC verificat. Folosește un SSID diferit de cel actual. Cu același SSID, asocierea deja activă ar putea confirma eronat o parolă nouă. Noua rețea trebuie să accepte WPA2-PSK, DHCP IPv4 cu mască /24 și răspuns la ping de la gateway. Nu e necesar internetul.
- Alege un singur hub. Evită modificările de IP și portalul de configurare în paralel.
- Instalarea fișierelor în Home Assistant nu trimite nimic pe hub. Doar confirmarea opțiunii de schimbare Wi-Fi inițiază pregătirea. Această protecție se aplică fluxului din integrare. Portalul separat din kit își păstrează comportamentul anterior.

## Transferul din Home Assistant

La confirmarea din interfață, Home Assistant transferă scriptul în memoria unei sesiuni Telnet private. Un pachet conține cel mult șapte linii. Hubul răspunde cu numărul pachetului, lungimea și suma MD5 calculată pe datele primite. Se verifică și suma scriptului decodat integral înaintea pregătirii.

Dacă răspunsul unui pachet lipsește sau este greșit, clientul rescrie pachetul respectiv, de cel mult trei ori în total pe sesiune. Dacă legătura se pierde sau comanda expiră, clientul închide sesiunea și reia transferul de la primul pachet pe o conexiune nouă. Sunt permise maximum trei sesiuni. O eroare definitivă oprește transferul înainte de trimiterea datelor Wi-Fi și înaintea pregătirii deconectării.

Comenzile `prepare` și `start` se trimit fiecare cel mult o dată. Dacă răspunsul la `start` se pierde, verifică adresa după MAC înainte să încerci din nou.

## Ce face hubul

1. Verifică MAC-ul, profilul Wi-Fi conectat, starea de pornire în mod client, copia Wi-Fi din `safe`, managerul IPv4 și accesul la gateway. O configurație pe care nu o poate verifica oprește testul.
2. La prima utilizare, copiază `/data/scripts/post_init.sh` în `post_init.sh.before-wifi-v1` alături de original. Inserează o singură verificare înaintea pornirii Wi-Fi. Verifică sintaxa și dacă restul fișierului a rămas identic. Dacă există deja verificarea din 0.37.44, o păstrează și înlocuiește atomic scriptul de recuperare înainte să pregătească testul.
3. Scrie și verifică o copie a rețelei vechi și a întregului `network.conf` în `/data/m1s_network/wifi-rescue-v1`. Marchează operația prin `armed` și sincronizează datele cu stocarea persistentă. Un proces separat așteaptă autorizarea de pornire. Fără ea proba se anulează.
4. După autorizare verifică din nou copia, trece managerul IPv4 la DHCP și scrie pe hub proprietățile persistente Aqara pentru SSID și parolă. Verifică valorile, elimină adresa activă și cere conectarea prin `mbasis_cli -nwk -c`. Serviciul nativ poate astfel să refacă profilul nou chiar dacă repornește. Fișierele `safe` păstrează profilul vechi în această etapă.
5. Prin `wpa_cli status` verifică asocierea completă la SSID-ul cerut. Așteaptă DHCP nativ. Dacă lipsește adresa și nu rulează alt client DHCP pe wlan0, încearcă `udhcpc` cu scriptul verificat. O adresă identică celei vechi necesită o reînnoire explicită.
6. Verifică IP-ul, masca, gateway-ul și răspunsul local, apoi repetă verificarea după cinci secunde. Actualizează `safe`, reverifică profilul, adresa și ruta și abia apoi închide testul prin redenumirea `armed` în `done`.

La eșec încearcă imediat rețeaua veche. La o întrerupere în timpul testului ori al restaurării, marcajul rămas pe disc declanșează revenirea înainte de pornirea Wi-Fi. Configurația statică anterioară include IP, mască, gateway, DNS și identificatorul butonului. Pentru DHCP se restabilește modul automat. Routerul decide adresa acordată.

După confirmarea finală, o repornire păstrează noua rețea. Identifică IP-ul primit după MAC. Dacă s-a schimbat subnetul, Home Assistant trebuie să aibă acces la el. Această operație nu mută brokerul MQTT sau serverul Home Assistant.

## Cum citești rezultatul

Mesajul din Home Assistant confirmă doar pornirea testului. Pașii din `/tmp/m1s_wifi_steps` permit identificarea etapei la care s-a oprit. La eșec după începerea schimbării, jurnalul include starea Wi-Fi, ID-ul profilului și PID-ul procesului când sunt disponibile. Acest jurnal nu include SSID-uri sau parole. Rezultatul local este în `/tmp/m1s_wifi_result` pe hub, disponibil până la repornire.

| Rezultat | Semnificație |
|---|---|
| `testing` | Testul este în curs. |
| `confirmed IP` | Rețeaua nouă a fost confirmată local. |
| `restored` | Configurația veche a fost restabilită. |
| `restored_at_boot` | Configurația a fost restaurată la pornire înaintea serviciilor Wi-Fi. |
| `restore_pending_boot` | Revenirea nu a putut fi confirmată. Copia rămâne pentru pornirea următoare. |
| `boot_restore_incomplete` | Verifică stocarea și serviciile de proprietăți. Marcajul rămâne pentru o nouă încercare. |

Recuperarea presupune stocare funcțională, pornirea scriptului original, vechea rețea disponibilă și IP-ul static liber. Un hub care era deja offline înaintea acestei versiuni nu a primit mecanismul de recuperare.

## Verificări locale

Din rădăcina sursei rulează `python -B -m unittest discover -s tests -p test_wifi_transaction.py`. Testele folosesc directoare temporare, date fictive, Wi-Fi simulat și procese shell locale. În Windows, testul procesului separat necesită Git Bash cu `nohup`.

Simulările includ relansarea serviciului Wi-Fi cu reutilizarea ID-ului 0, dispariția temporară a socketului, DHCP nativ și alternativ, răspuns pierdut de la clientul Aqara, parolă greșită, revenire pe vechiul SSID și pierderea asocierii la validare. Testele simulează întreruperea alimentării inclusiv între scrierile celor două proprietăți, în timpul actualizării fișierelor `safe`, imediat înainte de confirmare și în timpul restaurării. Un test separat verifică actualizarea de la mecanismul de pornire din 0.37.44.

Simularea șterge starea volatilă și reexecută etapa de recuperare pe o copie de test. Nu reproduce comportamentul electric al memoriei flash, temporizările exacte ale firmware-ului sau acoperirea radio.

## Proba de transport pe un M1S fizic

Au fost folosiți 17.901 octeți de date fictive, aceeași dimensiune ca scriptul Wi-Fi. Au trecut transferul normal, alterarea controlată a unui pachet, ignorarea deliberată a unei confirmări și simularea expirării unei comenzi. În ultimele trei probe, clientul a retransmis pachetul afectat sau a reînceput transferul pe o sesiune nouă. Suma de control finală a fost corectă de fiecare dată. Probele nu au creat fișiere pe hub și nu au pornit schimbarea Wi-Fi.
