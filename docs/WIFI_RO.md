# Schimbarea Wi-Fi pe M1S · 0.37.44b2

Versiune beta. Verificările de citire au trecut pe un hub cu BusyBox 1.22.1. Schimbarea propriu-zisă și întreruperile de alimentare au fost simulate pe calculator.

Înainte de deconectare se verifică scriptul DHCP. Pentru firmware-ul testat, `udhcpc` primește explicit calea `/etc/udhcp/simple.script` după verificarea fișierului. Pe un sistem cu altă versiune se poate folosi `/usr/share/udhcpc/default.script` dacă există, este executabil și trece verificarea de sintaxă. În lipsa unui script compatibil, proba este blocată și Home Assistant afișează motivul.

## Înainte de schimbare

- Păstrează pornite rețeaua veche și cea nouă. Notează adresa veche și MAC-ul hubului.
- Folosește o intrare existentă cu MAC verificat. Noua rețea trebuie să accepte WPA2-PSK, DHCP IPv4 cu mască /24 și răspuns la ping de la gateway. Nu e necesar internetul.
- Alege un singur hub. Evită modificările de IP și portalul de configurare în paralel.
- Instalarea fișierelor în Home Assistant nu trimite nimic pe hub. Doar confirmarea opțiunii de schimbare Wi-Fi inițiază pregătirea. Această protecție se aplică fluxului din integrare. Portalul separat din kit își păstrează comportamentul anterior.

## Ce face hubul

1. Verifică MAC-ul, profilul Wi-Fi conectat, starea de pornire în mod client, copia Wi-Fi din `safe`, managerul IPv4 și accesul la gateway. O configurație pe care nu o poate verifica oprește testul.
2. La prima utilizare, copiază `/data/scripts/post_init.sh` în `post_init.sh.before-wifi-v1` alături de original. Inserează o singură verificare înaintea pornirii Wi-Fi. Verifică sintaxa și dacă restul fișierului a rămas identic.
3. Scrie și verifică o copie a rețelei vechi și a întregului `network.conf` în `/data/m1s_network/wifi-rescue-v1`. Marchează operația prin `armed` și sincronizează datele cu stocarea persistentă. Un proces separat așteaptă autorizarea de pornire. Fără ea proba se anulează.
4. Folosește un profil temporar în `wpa_cli`. Așteaptă asocierea cu ID-ul și SSID-ul cerute. Elimină adresa veche din interfața activă, cere o adresă DHCP nouă și verifică masca, gateway-ul și accesul la acesta. Repetă verificarea după cinci secunde.
5. După verificări, persistă modul DHCP și noile date Wi-Fi. Verifică încă o dată legătura. Abia apoi retrage marcajul de revenire și elimină copia temporară cu datele vechi.

La eșec încearcă imediat rețeaua veche. La o întrerupere în timpul testului ori al restaurării, marcajul rămas pe disc declanșează revenirea înainte de pornirea Wi-Fi. Configurația statică anterioară include IP, mască, gateway, DNS și identificatorul butonului. Pentru DHCP se restabilește modul automat. Routerul decide adresa acordată.

După confirmarea finală, o repornire păstrează noua rețea. Identifică IP-ul primit după MAC. Dacă s-a schimbat subnetul, Home Assistant trebuie să aibă acces la el. Această operație nu mută brokerul MQTT sau serverul Home Assistant.

## Cum citești rezultatul

Mesajul din Home Assistant confirmă pornirea testului. Rezultatul local este în `/tmp/m1s_wifi_result` pe hub, disponibil până la repornire.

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

Au fost simulate întreruperi după pregătire, în timpul probei DHCP, la validare, după scrierea configurației IPv4, în timpul scrierii proprietăților Wi-Fi și al actualizării fișierelor de revenire. O altă probă întrerupe chiar restaurarea. Testele verifică și parole greșite, rețea greșită, adresă veche, gateway indisponibil, transfer incomplet și pierderea răspunsului de pornire.
