# Dragut IDE

<img src="dragut_1.png" alt="Dragut IDE logo" width="180" align="right">

A development environment for embedded systems, with verified program transfer for [yaZEKA BASIC](https://github.com/bemelab/yaZEKA-BASIC-for-esp32) on the ESP32. The current version is [dragut IDE.py](<dragut IDE.py>).

![Dragut IDE 4.4.0: a BASIC program uploaded and verified, with LIST and RUN output in the terminal](docs/images/main-window.png)

*Version 4.4.0 after an Upload. The screenshots were taken with the yaZEKA interpreter built for the PC on a simulated serial port, not with a board. Menus and buttons are in English; some messages are still in Turkish.*

## Auto Baud in 4.6.0

Connect to the dedicated yaZEKA serial console with auto status and Auto Baud enabled. Dragut tries the selected speed first and checks a framed reply to a NUL probe. The new firmware defaults to 115200. At READY, select a speed in the toolbar to switch both endpoints without reopening the port. Select Save Baud under Config > Settings before changing speed to persist it on the board. Leave it unchecked for session-only changes. A missing confirmation triggers device recovery at 9600 and a rescan. General USB disconnects require reconnecting.

Disable both automatic options before connecting unrelated serial devices. Scanning sends bytes at multiple baud rates. For a previous firmware without Auto Baud, disable Auto Baud and select 9600 before connecting.

## Automatic board status in 4.5.2

At 9600 baud Dragut sends ENQ (05 hex) without a newline to check console availability. A supporting board reports READY, INPUT, RUNNING or BUSY. Upload, Download and DISASM become available when idle. No BREAK or reset is sent automatically. Probing stops during transfers and after three unanswered attempts on firmware without status support. Disable yaZEKA auto status under Config > Settings before connecting unrelated serial equipment.

## Console state in 4.5.1

On a 9600 baud serial connection, wait for a complete Ready. line before using Upload, Download or DISASM. A newly opened connection starts in UNKNOWN. No probe is sent. For a running program, enter the requested value in the terminal or use BREAK (Ctrl+Shift+B) to stop execution. BREAK preserves the listing but ends execution and clears the continuation. It is never sent automatically. If you are already idle and have no prompt, BREAK also requests a fresh prompt.

INPUT? is inferred from common prompts such as N= and ?. Other prompts can show WAIT or RUNNING. User programs can print Ready. themselves, so check the terminal before transferring. Empty downloads leave the current editor intact.

## Themes in 4.5.0

Choose **View > Theme** or **Config > Settings > Theme**. Dragut remembers the selection across restarts.

- **Midnight** uses navy and turquoise, with DISASM beside the editor when opened.
- **Arctic** uses a light palette and lists open files on the left.
- **Carbon** uses charcoal and amber, with the terminal beside the editor.

## Run it

With Python 3, in the project folder:

```powershell
python -m pip install PyQt6 pyserial
python "dragut IDE.py"
```

## 4.4.0 · DISASM

Needs yaZEKA BASIC d5662f2 or newer board firmware with DISASM support. When the board is at `Ready.`, use the **DISASM** button or Ctrl+Shift+D. Do not send it while the program waits for INPUT: it can be taken as program input.

![DISASM window: line number, hex opcode, command and operand of the program on the board](docs/images/disasm.png)

The first tab (*Komutlar*, commands) shows the line number, hex opcode, command name and operand of the compiled program on the board. `00 UNKNOWN` also appears for implicit assignments. The *Postfix* tab shows the expression cache of the session; its indexes are not BASIC line numbers. DISASM does not evaluate expressions and does not send editor changes to the board.

For the simulation tests, use a `.pio/bridge.exe` built from the current source. The `YAZEKA_BRIDGE` environment variable selects another bridge file.

## 4.3.0 · Smart Upload and optional AUTH

**Upload** first verifies the program on the device and backs it up if there are changes. If the INFO reply lists PATCH and the changes are smaller than a full upload, it sends the deleted lines first, then the added and changed ones. Otherwise it uses a full transfer. If PATCH is rejected, it stops. At the end the whole content is checked with CRC32 and LIST. Only the sending gets shorter; the program on the board is still read in full.

Open devices need no Login. On a protected device, press **Login** and select your existing `LocalAuthKey.h`. The application does not write the key to its settings. Every command, and every retry, gets its own HMAC-SHA256 signature. In the signed terminal, use one printable ASCII command per line. ECHO stays off. After 300 seconds of inactivity you have to Login again. Use **Logout** before closing the connection. The session authenticates commands only: it does not authenticate replies and does not encrypt the serial line.

## 4.2.1 · 17 December 2026

### yaZEKA BASIC 1.21 • Protocol 1

1. Stop serial monitoring in any other application. Connect at 9600 baud while the board is idle and not waiting for INPUT. Leave **No reset** checked. The program is in RAM, so do not restart the board.
2. **INFO/SIZE** shows the protocol and the program size. **CRC32** shows the checksum of the program on the device. **ECHO ON/OFF** changes the persistent session preference; the other operations restore the previous echo state.
3. **Download** opens the verified program in a new, unsaved tab. **Verify** and **Compare / Diff** compare the device with the editor. A minus sign marks the device, a plus sign the editor.
4. **Upload** (Ctrl+U) uses the editor content at the start of the operation. It skips an identical program. If the program differs, it first saves the device program as a dated `.bak.bas` file next to the source file or, for untitled tabs, in the `Dragut Backups` folder in your user directory. If the backup fails, nothing is written. A successful change resets the variables on the board.
5. Line numbers must be unique, ascending and positive. At most 1000 lines are supported, with 512 printable ASCII characters per line. Put a single space between the number and the source, and no spaces at the end of a line.
6. Every frame waits for a numbered ACK and `Ready.`. Bad replies are retried three more times. Cancel may have to wait for the current reply to finish. If you cancel or lose the connection after UPLOAD END, the program on the board may already have changed: use **Verify** before uploading again.

Upload uses Protocol 1 only. It does not send NEW automatically; a manual NEW command deletes the program on the device. The ASCII, HEX and line-ending settings of the terminal affect only data sent by hand from the terminal.

### Offline tests

Set the `YAZEKA_ROOT` environment variable to the yaZEKA-BASIC-for-esp32 folder that contains `.pio/bridge.exe` and `.pio/authbridge.exe`, then run this in the project folder:

```powershell
python -m unittest -v test_dragut test_protocol1
```

If the variable is not set, the tests that need the C++ bridge are skipped. Use `--self-test` to check that the EXE starts.

## Build a Windows EXE

```powershell
python -m pip install pyinstaller
python -m PyInstaller --onefile --windowed --name Dragut-IDE-4.6.0 --add-data "dragut.png;." "dragut IDE.py"
```

## Older versions

- [First prototypes and Dragut 5](legacy/)
- [Dragut 6 and 7 sources and PyInstaller files](legacy/Dragut--IDE/)
- [BASIC test program](<legacy/Dragut--IDE/tests/full test.txt>) and [old test log](legacy/Dragut--IDE/tests/log00.txt)

The files named `dragut 6.py` in two different folders are separate versions. Old build output and executables are not included in the source archive.
