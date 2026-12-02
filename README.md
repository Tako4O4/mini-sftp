# mini-sftp

Aplicație sigură de transfer de fișiere, cu protocol TCP propriu. Utilizatorii se autentifică cu nume de utilizator și parolă, apoi pot încărca, descărca, lista și șterge propriile fișiere. Tot traficul rulează prin TLS.

Modul principal de utilizare: serverul rulează în Docker, iar clientul rulează direct de pe calculatorul dumneavoastră, cu `python -m client.main`.

## Funcționalități

- Autentificare cu nume de utilizator și parolă (sensibile la majuscule). Serverul stochează doar hash-uri scrypt cu sare.
- `UPLOAD`, `DOWNLOAD`, `LIST` și `DELETE` pentru fișierele fiecărui utilizator.
- Verificare SHA-256 după fiecare transfer. O nepotrivire duce la eliminarea fișierului.
- Transferurile întrerupte (upload și download) se reiau de unde au rămas.
- TLS pentru fiecare conexiune, cu un avertisment la pornirea serverului dacă certificatul a expirat, urmează să expire sau nu poate fi citit.
- Mai mulți clienți simultan.
- Cotă de stocare de 200 MiB per utilizator, care include și upload-urile nefinalizate.
- Numele fișierelor sunt verificate, astfel încât o cerere nu poate citi sau scrie în afara folderului utilizatorului.
- Consolă de operator pe server, pentru listarea utilizatorilor și a fișierelor, ștergerea unui fișier și oprirea serverului. Clienții conectați sunt anunțați înainte de a fi deconectați.

## Cerințe

- Docker cu Compose v2, pentru server
- Python 3.12 sau mai nou, pentru client (fără pachete suplimentare)

## Instalare

Rulați comenzile din folderul proiectului.

### 1. Porniți serverul

```sh
docker compose up -d
```

Prima pornire construiește imaginea și creează certificatul TLS în volumul Docker `mini-sftp-certs`. Serverul rulează în fundal și ascultă pe portul `5000`. Verificați că a pornit corect cu `docker compose logs server`.

### 2. Creați utilizatorii

```sh
docker compose run --rm server python -m server.auth add-user Alice
```

Vi se va cere o parolă (între 8 și 1024 de octeți). Numele de utilizator au între 3 și 32 de caractere, încep cu o literă și pot conține litere, cifre, `_` și `-`. Repetați pentru fiecare utilizator.

### 3. Copiați certificatul pe calculatorul dumneavoastră

```sh
mkdir -p certs
docker compose cp server:/app/certs/server.crt certs/server.crt
```

Clientul are nevoie de certificatul public ca să verifice serverul. Cheia privată rămâne doar în container. Repetați pasul dacă certificatul serverului se schimbă, adică dacă volumul `mini-sftp-certs` este șters.

### 4. Porniți clientul

```sh
python -m client.main
```

Tastați `HELP` pentru lista comenzilor. Acestea sunt `PING`, `REGISTER`, `LOGIN`, `LOGOUT`, `LIST`, `UPLOAD`, `DOWNLOAD`, `DELETE`, `HELP` și `EXIT`.

- `UPLOAD` cere calea unui fișier de pe calculatorul dumneavoastră. Fișierul este stocat sub propriul nume.
- `DOWNLOAD` cere un nume de fișier și un loc de salvare. Apăsând Enter, fișierul se salvează în `mini-sftp_downloads/<nume>`, în folderul din care ați pornit clientul. O cale tastată care include un folder este folosită exact cum a fost scrisă.
- Pentru a relua un transfer întrerupt, rulați din nou același `UPLOAD` sau `DOWNLOAD`, cu același fișier și aceeași destinație.

## Operare zilnică

| Acțiune | Comandă |
|---|---|
| Porniți serverul | `docker compose up -d` |
| Vedeți jurnalul serverului | `docker compose logs -f server` |
| Deschideți consola de operator | `docker compose attach server` (ieșire cu Ctrl-P, Ctrl-Q; nu cu Ctrl-C, care oprește serverul) |
| Adăugați un utilizator | `docker compose run --rm server python -m server.auth add-user Alice` |
| Opriți serverul | `docker compose down` (datele rămân) |
| Opriți și ștergeți toate datele | `docker compose down -v` (șterge utilizatorii, fișierele și certificatul) |

Consola de operator acceptă comenzile `users`, `files [utilizator]`, `delete <utilizator> <fișier>`, `help` și `shutdown`. Comanda `shutdown` cere confirmarea cu `yes`, apoi anunță clienții conectați și oprește serverul.

## Configurare

Setările pot fi schimbate cu variabile de mediu. Valorile implicite sunt potrivite pentru un singur calculator. Docker Compose le setează deja pentru server.

| Variabilă | Implicit | Înțeles |
|---|---|---|
| `MINI_SFTP_BIND_HOST` | `127.0.0.1` | Adresa pe care ascultă serverul (`0.0.0.0` în Docker) |
| `MINI_SFTP_SERVER_HOST` | `127.0.0.1` | Adresa serverului la care se conectează clientul |
| `MINI_SFTP_PORT` | `5000` | Portul |
| `MINI_SFTP_SERVER_NAME` | `localhost` | Numele pe care trebuie să îl acopere certificatul |
| `MINI_SFTP_DATA_DIR` | `data/` | Baza de date a utilizatorilor și folderele utilizatorilor |
| `MINI_SFTP_CERT_DIR` | `certs/` | Certificatul și cheia |
| `MINI_SFTP_CERT_NAMES` | `localhost 127.0.0.1 server` | Numele pe care le pune entrypoint-ul Docker într-un certificat nou |

## Rulare fără Docker (pentru dezvoltare)

Serverul poate rula și direct pe calculator, dar nu în același timp cu serverul din Docker, deoarece ambele folosesc portul `5000`.

```sh
mkdir -p certs
openssl req -x509 -newkey rsa:2048 -nodes -days 365 \
  -keyout certs/server.key -out certs/server.crt \
  -subj "/CN=localhost" \
  -addext "subjectAltName=DNS:localhost,IP:127.0.0.1"
chmod 600 certs/server.key
python -m server.auth add-user Alice
python -m server.main
```

Apoi clientul se pornește la fel, cu `python -m client.main`. Certificatul local din `certs/` trebuie să fie cel folosit de server.

## Unde sunt păstrate datele

| Cale | Conținut |
|---|---|
| Volumul Docker `mini-sftp-data` | Baza de date a utilizatorilor și fișierele fiecărui utilizator |
| Volumul Docker `mini-sftp-certs` | Certificatul TLS și cheia privată ale serverului |
| Volumul Docker `mini-sftp-downloads` | Folderul de lucru al clientului din container (neutilizat în modul principal) |
| `certs/` | Certificatul public copiat de pe server, folosit de client |
| `mini-sftp_downloads/` | Descărcările clientului, în folderul din care a fost pornit |

`data/`, `certs/` și `mini-sftp_downloads/` sunt trecute în `.gitignore` și nu sunt niciodată comise. Upload-urile nefinalizate pe care nimeni nu le continuă timp de 7 zile sunt șterse data viitoare când utilizatorul respectiv se autentifică.

## Dezvoltare

Testele rulează local, nu în Docker:

```sh
python -m pip install pytest ruff
python -m pytest -v
ruff check .
ruff format --check .
```

Testele folosesc foldere temporare, deci nu ating niciodată `data/` sau `certs/`.

## Structura proiectului

```
client/main.py       programul client: comenzi și bucla de terminal
server/main.py       server: conexiuni, handlere de protocol, oprire
server/auth.py       baza de date a utilizatorilor, hash-uirea parolelor, comanda add-user
server/storage.py    stocarea fișierelor, verificarea numelor, cotă, reluare
server/console.py    consola de operator de pe server
shared/config.py     adresa, portul, timeout-urile și locațiile fișierelor
shared/protocol.py   încadrarea mesajelor și cadrele de date
shared/tls.py        contextele TLS și verificările certificatului
Dockerfile           imaginea serverului
compose.yaml         serviciile Docker și volumele
scripts/             generarea certificatului și pornirea containerului
tests/               teste automate
```
