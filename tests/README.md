# Teste locale

Din rădăcina proiectului, cu Python și un interpretor POSIX sh disponibil în PATH, rulează

```sh
python -m unittest discover -s tests
```

Pe Windows poți folosi sh din Git Bash. Pentru BusyBox, setează M1S_TEST_BUSYBOX la calea executabilului.

Pentru testul C al preîncărcării și al bufferului circular, din rădăcina proiectului rulează `python -B native/check_prefill.py zig`. Testele RT2 folosesc numai conexiuni locale sau simulate.
