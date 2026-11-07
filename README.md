# GitQuick

Commit, push e creazione di repository GitHub in un click, con stile GitHub Desktop.

## Cosa fa
- Trascini una cartella (o la scegli) e fai commit, push e creazione della repository.
- Repository nuova, esistente o già collegata; pubblica o privata.
- IA facoltativa (Gemini, OpenAI o Claude) per messaggi di commit, nome, descrizione e README.
- Programmi da aprire per ogni progetto (doppio clic sul progetto).
- Auto-push quando Claude Code finisce una risposta (hook).
- Gestione di file grandi con Git LFS, solo dopo il tuo permesso.
- **Struttura automatica** (casella nel pannello commit): sposta i file sciolti in `src/`, `docs/`, `tests/`, `assets/`
  senza mai sovrascrivere e senza toccare ciò che build/README citano per nome; il codice si sposta solo tutto insieme.
  Progetti con struttura propria (Godot, npm, Maven, Cargo, Go, .NET...) non vengono toccati.
- **Installatori**: gli `.exe`/`.msi` vanno nella cartella `releases/` (ignorata da git, come si fa professionalmente:
  i binari non devono finire nella storia del repository) e dopo il push vengono pubblicati come **GitHub Release**
  (tag ricavato dal nome, es. `v1.2.0`). Serve il permesso `repo` del token.

- **Home** con una box colorata per progetto (ultimo commit, data creazione, notifiche), pulsante **Commit** verde automatico (IA) per i progetti con modifiche, progetti fissabili, notifiche dei commit fatti da altri (campanella rossa), aggiornamento con ⟳. Nella pagina Modifica le caselle si allargano trascinando il bordo inferiore.

- **AI-Auto commit** (pagina nella barra in alto o popup dal menu ⋯): scegli le IA (per ora Claude Code) per cui fare commit e push automatici quando finiscono di lavorare. L'attivazione va confermata a ogni apertura di GitQuick; l'hook agisce solo se è attiva.

## Requisiti
Windows, Git installato. Per ricompilare: Python 3 con `customtkinter tkinterdnd2 requests pyinstaller pywin32 pillow`.

## Primo avvio
Nessuna chiave è inclusa. All'avvio GitQuick apre GitHub per creare il token e lo prende dagli appunti.
La IA si aggiunge da Impostazioni → Aggiungi IA.

## File
| File | A cosa serve |
|---|---|
| `gitquick.py` | Il programma |
| `build.bat` | Ricompila il programma e il collegamento sul desktop |
| `build_installer.bat` | Ricompila anche l'installatore e lo mette sul desktop |
| `installer.py` / `make_payload.py` | Procedura guidata di installazione e pacchetto dei file |
| `Apri cartella log.bat` | Apre i log (`%APPDATA%\GitQuick\logs`) |

Impostazioni, token e chiavi sono in `%APPDATA%\GitQuick` (cifrati con Windows), mai in questa cartella.

## Installazione, aggiornamento e disinstallazione
- L'installatore (`GitQuick_Installa_*.exe`) rileva se GitQuick è già installato e propone **Aggiorna**, **Reinstalla** o **Disinstalla**.
- Aggiornando, impostazioni, token e chiavi restano; il vecchio sorgente va in `sorgente_precedente`.
- Disinstallando, può salvare token e chiavi in **`Token Api Key.txt`** sul desktop (in chiaro: cancellalo dopo averli messi al sicuro).


