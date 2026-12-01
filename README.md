# mini-sftp

Aplicație sigură de transfer de fișiere, cu protocol TCP propriu. Utilizatorii se autentifică cu nume de utilizator și parolă, apoi pot încărca, descărca, lista și șterge propriile fișiere. Tot traficul rulează prin TLS.

## Funcționalități

- Autentificare cu nume de utilizator și parolă. Serverul stochează doar hash-uri scrypt cu sare.
- `UPLOAD`, `DOWNLOAD`, `LIST` și `DELETE` pentru fișierele fiecărui utilizator.
- Verificare SHA-256 după fiecare transfer. O nepotrivire duce la eliminarea fișierului.
- Transferurile întrerupte (upload și download) se reiau de unde au rămas.
- TLS pentru fiecare conexiune, cu un avertisment la pornire dacă certificatul a expirat, urmează să expire sau nu poate fi citit.
- Mai mulți clienți simultan.
- Cotă de stocare de 200 MiB per utilizator, care include și upload-urile nefinalizate.
- Numele fișierelor sunt verificate, astfel încât o cerere nu poate citi sau scrie în afara folderului utilizatorului.
- Consolă de operator pe server, pentru listarea utilizatorilor și a fișierelor, ștergerea unui fișier și oprirea serverului. Clienții conectați sunt anunțați înainte de a fi deconectați.

## Cerințe

- Python 3.12 sau mai nou (testat cu 3.14)
- `openssl`, pentru crearea certificatului TLS
- Pentru dezvoltare: `pytest` și `ruff`

## Instalare

Rulați toate comenzile din folderul proiectului.

### 1. Creați certificatul TLS

```sh
mkdir -p certs
openssl req -x509 -newkey rsa:2048 -nodes -days 365 \
  -keyout certs/server.key -out certs/server.crt \
  -subj "/CN=localhost" \
  -addext "subjectAltName=DNS:localhost,IP:127.0.0.1"
chmod 600 certs/server.key
```

Certificatul este valabil un an. Serverul avertizează când certificatul a expirat sau când expiră în mai puțin de 30 de zile. Pentru reînnoire, rulați din nou aceleași comenzi și reporniți serverul.

### 2. Creați un utilizator

```sh
python -m server.auth add-user alice
```

Vi se va cere o parolă (între 8 și 1024 de octeți). Numele de utilizator au între 3 și 32 de caractere, încep cu o literă și pot conține litere, cifre, `_` și `-`.

### 3. Porniți serverul

```sh
python -m server.main
```

Serverul ascultă pe `127.0.0.1:5000` și afișează câte o linie pentru fiecare conexiune și comandă. Consola lui acceptă aceste comenzi:

| Comandă | Acțiune |
|---|---|
| `users` | Listează utilizatorii înregistrați |
| `files [utilizator]` | Listează fișierele unui utilizator, sau ale tuturor utilizatorilor |
| `delete <utilizator> <fișier>` | Șterge un fișier al unui utilizator |
| `help` | Afișează lista comenzilor |
| `shutdown` | Oprește serverul, după confirmarea cu `yes`. Clienții conectați sunt anunțați și deconectați |

Apăsarea Ctrl-C oprește, de asemenea, serverul în mod curat.

### 4. Conectați-vă cu clientul

Într-un alt terminal:

```sh
python -m client.main
```

Tastați `HELP` pentru lista comenzilor. Acestea sunt `PING`, `REGISTER`, `LOGIN`, `LOGOUT`, `LIST`, `UPLOAD`, `DOWNLOAD`, `DELETE`, `HELP` și `EXIT`.

- `UPLOAD` cere calea unui fișier local. Fișierul este stocat sub propriul nume.
- `DOWNLOAD` cere un nume de fișier și un loc de salvare. Apăsând Enter, fișierul se salvează în `mini-sftp_downloads/<nume>`, în folderul din care ați pornit clientul. O cale tastată care include un folder este folosită exact cum a fost scrisă.
- Pentru a relua un transfer întrerupt, rulați din nou același `UPLOAD` sau `DOWNLOAD`, cu același fișier și aceeași destinație.

## Unde sunt păstrate datele

| Cale | Conținut |
|---|---|
| `data/users.db` | Conturile utilizatorilor (doar parole hash-uite) |
| `data/files/<utilizator>/` | Fișierele fiecărui utilizator și upload-urile nefinalizate (`*.part`) |
| `certs/` | Certificatul TLS și cheia privată |
| `mini-sftp_downloads/` | Folderul implicit de descărcare, creat în folderul de lucru al clientului |

`data/` și `certs/` sunt trecute în `.gitignore` și nu sunt niciodată comise. Upload-urile nefinalizate pe care nimeni nu le continuă timp de 7 zile sunt șterse data viitoare când utilizatorul respectiv se autentifică.

## Dezvoltare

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
tests/               teste automate
```
