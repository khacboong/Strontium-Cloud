# Strontium Cloud

Your files. Your hardware. Your cloud.

Strontium Cloud turns a computer you own into a private cloud drive for you, your family or your class. You use it in a desktop app or in any browser, and **the same link works for both**. It is free and written in Python with PySide6.

![The desktop app: pages at the far left, then the folder tree, then the files](docs/desktop.png)

![The browser version with dark mode and another color](docs/browser.png)

- [Set it up](#set-it-up)
- [Choose where files are stored](#choose-where-files-are-stored)
- [Open it on other devices](#open-it-on-other-devices)
- [Build the client app](#build-the-client-app)
- [Invite people and share](#invite-people-and-share)
- [Let people sign in with Google or Microsoft](#let-people-sign-in-with-google-or-microsoft)
- [Send two-factor codes by email](#send-two-factor-codes-by-email)
- [Select, move and download](#select-move-and-download)
- [Watch videos](#watch-videos)
- [Reach it from anywhere with Funnel](#reach-it-from-anywhere-with-funnel)
- [Sync and photo backup](#sync-and-photo-backup)
- [Security](#security)
- [Backups, updates and problems](#backups-updates-and-problems)
- [What it can't do yet](#what-it-cant-do-yet)

## What you get

- Selecting several files with a box, like on your desktop
- Uploads and downloads that you can pause, resume and stop, with size, percentage, speed and time left
- Folder tree with drag and drop, list and card views, search, stars, trash with 30 days to restore
- Previews for photos, videos, music, PDFs, Office files, text and code
- Videos in up to 1080p that switch to a lower quality by themselves when the connection is slow, and a choice of quality and speed
- Up to 100 earlier versions of each file, comments and an activity history
- Text, Markdown and code files that several people can edit at the same time
- Accounts with 30 GB each (you can change it), sign-up with your approval, sign-in with Google or Microsoft, two-factor login with an app or by email, and groups, plus shared drives
- Sharing with people, with keys, or with public links that can have a password and an end date
- Folder sync and photo backup in the desktop app
- Light and dark mode, and a color of your choice
- Apps for Mac, Windows and Linux that people install from Settings, and that update themselves from your server
- An **Info** page in Settings with the version, the license and links to this project
- One storage folder that you choose, and can move to another folder or disk later
- Every upload is checked: the server compares the SHA-256 of what arrived with the original. Uploaded folders travel as one ZIP and are unpacked on the server. Downloads are checked too.

## Set it up

Do this once, on the computer that will store the files. It has to be on when you want to use the cloud.

1. Install **Python 3.10 or newer** from [python.org](https://www.python.org/downloads/). On Windows, tick **Add python.exe to PATH**.
2. Download this project: **Code > Download ZIP** above, then unpack it. Or run `git clone https://github.com/khacboong/Strontium-Cloud.git`.
3. Start it.
   - **Windows:** double-click `start.bat`
   - **macOS and Linux:** open a terminal in the folder and run `./start.sh`

   The first time, it shows the Python it found and asks **Create a new Python environment?**
   - **yes** makes a new one in this folder, only for Strontium Cloud. Choose this if you're not sure.
   - **no** uses the Python it found and installs the packages there.

   Some Pythons, such as Homebrew's, don't allow packages to be added, so then it only offers a new one. It remembers your answer. To change it later, run `./start.sh --choose-python` (Windows: `start.bat --choose-python`). Installing takes a few minutes.
4. Name your server, for example *Bond Local Cloud*, and create the owner account. People see this name when they connect. You can change it later under **Settings > Name and address**. The same page shows where files and accounts will be stored. Press **Choose another folder** there to use another folder or disk. If Windows asks about the firewall, allow **private networks**.

That's it. This computer is now the server, at `localhost`, and there is only this one cloud: the app here always opens it. Drop some files into the window. Everything else is in **Settings** at the bottom left: your profile and password, dark mode and colors, sync, and for the owner the server, people and Funnel. Closing the window keeps the cloud running in the tray, and **Quit** stops it.

Optional: install [LibreOffice](https://www.libreoffice.org/download/) on the same computer. Office previews then look like the real document. Without it you get a simpler view.

### Commands in the terminal

The terminal window stays open while the cloud runs. Type a command after the `>` and press Enter:

| Command | What it does |
|---|---|
| `help` | Lists the commands |
| `status` | Whether the cloud and the Funnel are running, and the address |
| `open` | Opens the cloud in your browser |
| `port 9000` | Changes the port and restarts. The Funnel uses the next number, here 9001. Apps and bookmarks with the old port need the new one. |
| `build` | [Builds the client app](#build-the-client-app) |
| `restart` | Stops the cloud and starts it again |
| `stop` | Stops the cloud and its Funnel |

**Quit** in the tray and closing the terminal window also stop the cloud and its Funnel. If the computer crashed or was switched off, Tailscale may keep an old Funnel. It leads nowhere, and the next start cleans it up. A tunnel you run yourself isn't touched.

<details>
<summary><b>A home server without a screen</b></summary>

Run `./start.sh server` (Windows: `start.bat server`). It prints its addresses and a setup code. Open the network address in a browser on another device and enter the code to create the owner account.

To start it with a Linux computer, save this as `/etc/systemd/system/strontium.service`, change the user and the path, and run `sudo systemctl enable --now strontium`:

```ini
[Unit]
Description=Strontium Cloud
After=network-online.target
Wants=network-online.target

[Service]
User=YOUR_USER
ExecStart=/home/YOUR_USER/Strontium-Cloud/start.sh server
Restart=on-failure

[Install]
WantedBy=multi-user.target
```

Without a terminal, for example when the system starts it, it doesn't ask and creates a new Python environment.

Useful options: `--data FOLDER` (where files are stored), `--port`, `--funnel-port`, `--host 127.0.0.1` (hide it from the home network). `--help` lists all.

</details>

<details>
<summary><b>Start the desktop app when you sign in</b></summary>

- **Windows:** press Win+R, enter `shell:startup`, and put a shortcut to `start.bat` in the folder that opens. Add ` --hidden` to the end of the shortcut's target to start in the tray.
- **Linux:** add `/path/to/Strontium-Cloud/start.sh --hidden` to your desktop's startup programs.

</details>

## Choose where files are stored

One folder holds everything the server stores: the uploaded files and the database with the accounts. To move it, on the server's own computer:

1. Open **Settings > Storage folder** and choose a folder, for example on another disk. An empty one is used as it is. If there is something in it already, a new folder is made inside.
2. Confirm. The server copies everything, checks every file, and only then switches to the new folder. The cloud pauses for a moment while it switches.
3. Look around in your cloud, then press **Delete the old copy** to free the space. Until then the old folder stays as it was.

If the move is interrupted or the disk is full, the cloud keeps using the old folder. Choose the same folder again to continue.

**If the disk isn't connected when the server starts,** it tells you which folder is missing and stops. It doesn't start an empty cloud. Connect the disk and start it again.

Without a screen, stop the server first:

- `./start.sh server --move-data /path/to/folder` moves everything there.
- `./start.sh server --use-data /path/to/folder` uses a cloud that is already in that folder, for example after a disk got another name or you restored a backup.
- `./start.sh server --data /path/to/folder` uses a folder for this start only.

Use a disk that stays connected, not a folder that iCloud, Dropbox or a similar program syncs, because that can damage the database. Disks formatted as exFAT or FAT can't limit who may read the files, so everyone who uses that computer can.

## Open it on other devices

The owner finds the link under **Settings > Name and address**.

| Where you are | Link |
| --- | --- |
| On the home computer | `http://localhost:8765` |
| On your home network | `https://192.168.x.x:8765` |
| Anywhere, with Funnel on | the `https://` address Funnel shows |

- **Browser:** open the link and sign in.
- **Desktop app:** [build the client](#build-the-client-app) and copy it to that computer. Without building, download this project there and run `./start.sh client` (Windows: `start.bat client`).
- **Phone:** press your picture at the bottom left, choose **Connect a phone** and scan the code. It works once, and signs the phone in without typing a password.

**On the home network, the browser warns about the certificate the first time.** Nobody issues certificates for home addresses, so your cloud makes its own. You can compare it with the fingerprint under **Settings > Name and address**, then continue. The desktop app remembers the certificate and refuses any other, and a client with a locked address has it built in. Funnel addresses don't show this warning, and neither does `localhost`.

## Build the client app

The client is the desktop app for everyone else. It has no server inside and doesn't need Python.

1. Start the server, so that it can be checked.
2. Open a second terminal in the project folder and run `./start.sh build` (Windows: `start.bat build`).
3. Answer the questions: **may people change the server address**, **what is the address**, and **which version** this is. It contacts the server, shows its name and asks if that's the right one.
4. Say yes to **Put version … on your server now?** People then find the app in their browser under **Download app**.

The finished app is in the `dist` folder. What it does the first time depends on your answers:

| Your answers | The first start |
| --- | --- |
| An address, and changing is allowed | Shows the server's name and asks **Is this the right server?** *Yes* saves it. *No* lets people paste another address, which is checked the same way. |
| `none` as the address | Asks for the address first, then shows the name and asks. |
| An address, and changing is not allowed | Connects by itself. The app has no way to change it, so a new address means building it again. |

After that it connects by itself. If changing is allowed, **Change server** is under **Settings > Server address** and on the sign-in page.

**Which address?**

- `localhost` always means *the computer the app runs on*. Such a client only works on the server's own computer, which is fine for trying it out.
- A home network address such as `https://192.168.1.20:8765` works on your Wi-Fi. Reserve it in your router, or it may change.
- A Tailscale [Funnel](#reach-it-from-anywhere-with-funnel) address works everywhere and stays the same.

**Windows and Linux:** an app can only be built on its own system. GitHub builds those two from the same code, without your address in them. `./start.sh build` downloads them, adds your address and version on your computer, and puts them on your server too. This works once this project's `main` branch on GitHub has the same code as your folder. If the code differs, it says so and leaves them out, and **Download app** shows *Not available yet* or keeps the last version. For Macs with an Intel chip, build on such a Mac.

**The first start shows a warning,** because no paid Apple or Microsoft certificate signed the app. On a Mac, open **System Settings > Privacy & Security** and press **Open Anyway**. On Windows, press **More info**, then **Run anyway**. The page where people install it says this too. Updates don't show it again.

### Updates

The client asks its own cloud server for a newer version **at every start**. If there is one, it downloads it, checks it, and restarts by itself. **Later** skips it until the next start. To give everyone a new version, run `./start.sh build` again, press Enter for the next number, and put it on your server.

- **Versions** have three numbers from 0 to 99, such as `0.0.1`. A first number of 0 means a test version. After `0.0.9` comes `0.0.10`, and after `0.0.99` comes `0.1.0`. Apps only take a higher version, never a lower one.
- **Only you can make updates.** The first build makes a key in `update-key.pem`, in your user profile and not in the project: `~/Library/Application Support/StrontiumCloud` on a Mac, `%LOCALAPPDATA%\StrontiumCloud` on Windows, `~/.local/share/strontium-cloud` on Linux. Apps refuse every update that wasn't signed with it, even from your own server. **Keep a copy of it somewhere safe and never share it.** Without it, everyone has to install the app again by hand.
- **A failed update changes nothing.** The new version is started once as a test before it takes the place of the old one. If the download breaks off, is damaged, or the new version doesn't start, the old one goes on.
- The address, whether it can be changed, and the sign-in stay as they were in the installed app. A build with another address therefore doesn't move people to it.
- Without the server, or without a newer version, the app starts as always.
- On the server's own computer, the app is started from the project folder and isn't updated this way.

Without questions: `./start.sh build --address https://192.168.1.20:8765 --no-change --publish --yes`

Locking the address keeps people from changing it by accident or in the app. It can't stop someone who takes the program apart on their own computer. What protects your files is that everyone has to sign in.

## Invite people and share

**Let people sign up:** they open your link and choose **Create an account**. The account can't be used until you approve it. A number on **Settings** shows that someone is waiting, and you approve or decline them under **Settings > People**. On the same page, **New accounts** lets people in without approval, or turns sign-up off. Don't let everyone in without approval while Funnel is set to **Anyone I share with**: then anybody on the internet can get an account.

**Invite:** **Settings > Invites**. Nobody has to approve invited people. Set a storage limit and send the invite link. It opens in the browser, or can be pasted into the app under **I have an invite code**. The link uses the address of the tunnel you picked under Funnel. If people outside can't use it, the page says why.

**Storage limits:** every account gets 30 GB, including yours and accounts from before this limit existed. Under **Settings > People** you can change the standard limit for new accounts, or press **Manage** to change it for one person. An empty field means no limit. Earlier versions and the trash count too. Someone who is over the limit keeps all files, but can't upload more. Shared drives have no limit.

Under **Settings > People** you can also reset passwords and turn accounts off.

**Share a file or folder:** right-click > **Share**.

- **People:** type the exact username of a person, or the exact name of a group, and choose view, comment or edit. It appears under their **Shared** page. Remove them whenever you like.
- **Share key:** a short code that people with an account type in. Set when it ends and how many people can use it. Cancelling a key takes access away from everyone who used it.
- **Public link:** opens without an account. You can add a password and an end date.

People outside your home need Funnel set to **Anyone I share with**.

**Usernames are private.** There is no list of the people here, and no suggestions while typing. People tell each other their username, which is under **Settings > Sharing**. A wrong username, someone who blocked you, and someone who only takes files from trusted accounts all give the same answer, and guessing is limited to ten tries in five minutes. People who share with each other see their *names*. Someone who never entered a name shows their username there. Only the owner of the cloud sees all accounts.

**Who can share with you:** under **Settings > Sharing**, choose everyone who knows your username, or only accounts on your trusted list. The second one also hides what others shared before, and what they share with your groups, until you trust them.

**Block an account:** on the same page, or right-click something under **Shared**. You two can't share with each other, and what you already shared directly or through a group is hidden on both sides. No files are deleted, and unblocking brings everything back. If you are both in a group, you stay in it and still get what the others share. Public links work without an account, and the members of a shared drive are up to its manager, so a block changes neither.

## Let people sign in with Google or Microsoft

Optional. Someone you already approved gets straight in with one click. Someone new waits under **Settings > People** until you approve them, unless you changed that rule. People who already have an account connect Google or Microsoft under **Settings > Password and security**. The same email address alone never opens an account.

**You set it up once, on Google's and Microsoft's own pages.** Those pages give you an *ID* and a *secret*, which prove to them that the request comes from your cloud. Open **Settings > Google and Microsoft**. It has the five steps for each, the addresses to copy, and the two fields to paste into. The buttons appear after **Check and turn on** worked. Use one of them or both.

- **For other devices, turn on [Funnel](#reach-it-from-anywhere-with-funnel) first.** Google and Microsoft send people back only to `localhost` or to a name with real HTTPS, never to a home address such as `192.168.1.20`. If your Funnel address changes, as it does with quick Cloudflare tunnels, add the new one on their pages.
- **Microsoft** asks people without a work or school account to sign up for Azure first, which may ask for a payment card. Google doesn't.
- **Warnings:** your cloud only asks for the name and the email address. Google shows its "unverified app" warning only to apps that want more than that. Its page may show your cloud's address instead of a name, and Microsoft's may say *unverified*, because only verified companies get rid of that. Browsers can still show a red "dangerous site" page for any private cloud with a sign-in page. That is decided by Google Safe Browsing, not by this project. If it happens, ask for a review in [Google Search Console](https://search.google.com/search-console). Your cloud tells search engines not to list it.
- **Two-factor login:** the one on someone's Google or Microsoft account protects this way in. If they also turned on two-factor login here, its code is still asked for. **Require two-factor login from outside** also still applies, because Google and Microsoft don't reliably say whether they asked for a second step.
- The secret stays in the server's database. It is never shown again, printed, or built into the client.

## Send two-factor codes by email

Optional. Two-factor login works with an authenticator app without any setup. If you also want to offer codes by email, your cloud needs a mail account to send them from:

1. Open **Settings > Email** as the owner.
2. For Gmail, keep `smtp.gmail.com` and port `587`. The username is your Gmail address. The password is an [app password](https://myaccount.google.com/apppasswords), which Google only offers when 2-Step Verification is on for your account. Another mail account works too, if it has SMTP with a password.
3. Press **Test and turn on**. A test email goes to your own address, and nothing is saved unless that works.

After that, everyone finds **Use email** under **Settings > Password and security**. They can use any email address. A code works once, for 10 minutes, and each person gets ten an hour at most. If no email arrives, a backup code still gets them in.

- **The app is safer than email.** Someone who gets into your mailbox also gets your codes. This matters most if you sign in with Google and get the codes in the same Gmail account.
- The mail password stays in the server's database, in your storage folder. It is never shown again, printed, built into the client or part of this project's files. It is only sent encrypted, to the mail server you entered.

## Select, move and download

- **Several files:** drag a box over them. In the list, start on an empty part of a row, because dragging a name or an icon moves the file. Hold Shift or Ctrl (Mac: Cmd) to add to what is selected. Ctrl+A selects everything. On a phone, hold one file, close the menu, then tap the others.
- **Move them:** drag any selected file to a folder, and all of them go along.
- **Downloads:** **Download** saves to your Downloads folder, and never replaces a file there. **Download as…** in the same menu lets you choose the folder and the name first. In a browser, only Chrome and Edge offer it. A panel opens with the status, the size so far and in total, the percentage, the speed and the time left, and with **Pause** and **Stop**. A click on a transfer shows or hides its details. Several files or a folder arrive as one ZIP. After a pause or a lost connection, a download continues where it stopped. What is finished or stopped leaves the panel by itself, and the panel closes with the last one. What failed stays, with **Try again**.
- **Paths:** the details of a transfer show where it goes: a folder in the cloud for an upload, and a file on your computer for a download. **Change** picks another place while it runs, and nothing is sent again. Until a transfer is complete, it waits in a temporary place, and only the finished file moves to its folder. If that disk is full or unplugged, the app keeps the finished download, so you can choose another folder.

In a browser, downloads up to 500 MB (200 MB on phones) work the same way. Chrome and Edge ask where to save larger ones, and still show the panel. Safari and Firefox hand larger ones to the browser's own download list, and you pause them there. Pages of public links always use the browser's own list. A web page can't see the folders of your computer, so it can't show a full path. Chrome and Edge let you change where a download of up to 500 MB is saved. Safari and Firefox always use the browser's own download folder. Uploads show and change their path in every browser. A paused download is lost when you close the page or quit the app.

## Watch videos

Open a video and use the two buttons next to its name in the browser, or below the video in the desktop app:

- **Quality:** Auto, or a fixed one from 1080p down to 240p. Auto starts with the best quality up to 1080p. When the connection can't keep up, it goes down until the video runs smoothly or the lowest quality is reached. In the browser it also goes up again when the connection gets better.
- **Speed:** from 0.5× to 2×.

Your file is never changed. The server's computer makes the other qualities with ffmpeg while you watch, which keeps its processor busy. They are kept in the storage folder for next time, in `videos`, and use at most 5 GB, or a tenth of the free space if that is less. The oldest go first. Videos in formats that browsers can't play, such as HEVC and most MKV files, are converted too.

## Reach it from anywhere with Funnel

Funnel opens an encrypted tunnel, so you don't change anything on your router. It's off until the owner turns it on under **Settings > Funnel**.

**First choose who can reach the cloud:**

- **Home network only:** nothing is reachable from outside.
- **My devices:** only devices that signed in at home, or were connected with a code, work from outside.
- **Anyone I share with:** people can sign in from anywhere, and public links work.

**Then choose the tunnel:**

| Tunnel | Good for | What to do |
| --- | --- | --- |
| **Tailscale** (recommended) | A steady address for free | [Install it](https://tailscale.com/download) on the home computer and sign in, then press Apply. If Tailscale asks you to allow Funnel, the page shows the link. With **My devices**, install Tailscale on those devices too. |
| **Cloudflare quick tunnel** | Trying it out, no account | [Install cloudflared](https://developers.cloudflare.com/tunnel/downloads/) and press Apply. The address changes at every start, and Cloudflare means it for testing only. |
| **Cloudflare Tunnel** | Your own domain | Create a tunnel in the Cloudflare dashboard, point its hostname at `http://localhost:8766`, and paste the address and token. |
| **ngrok** | Quick setup with an account | [Install it](https://ngrok.com/download) and paste your authtoken. The free plan has a small monthly data limit, which photos and videos use up fast. |
| **My own** | You already run a proxy | Point it at `http://localhost:8766` and enter its public `https://` address. |

Always point a tunnel at port **8766**, never at 8765. That is how the cloud knows that a visitor comes from outside.

## Sync and photo backup

**Computers:** open **Settings > Sync and photo backup** in the desktop app.

- **Sync a folder** keeps a folder on this computer and My files the same. If a file changed on both sides, both versions are kept. Files that sync deletes go to a trash first, and it stops and asks before it deletes many files at once.
- **Photo backup** copies new photos and videos to `Photos/year/month`. It never deletes anything from your computer.

**Phones:** there is no Strontium Cloud phone app. The website works on phones, and you can upload photos there by hand. For automatic sync and photo backup, use any app that supports **WebDAV**. Under **Settings > Phone and app sync**, create an app password, then enter the address, username and password it shows. Some phone apps refuse the home certificate, so use your Funnel address with those.

## Security

No system is unhackable, and this one hasn't been audited by anyone independent. It is built to make break-ins hard and to limit the damage:

- All traffic between devices is encrypted. Plain `http://` works only on the home computer itself.
- People can make accounts themselves, but these wait for your approval unless you change that. Sign-ups are limited, so nobody can flood the list. Someone who tries a username can find out that it's taken.
- Passwords are stored as Argon2 hashes, sign-in tokens only as hashes, and repeated wrong guesses are slowed down and blocked.
- Two-factor login is available to everyone. **Turn it on for the owner before you open Funnel.** You can also require it for every sign-in from outside.
- Once someone has two-factor login on, every sign-in with a password, Google or Microsoft asks for a code. So does changing the password, the email address for codes or two-factor login itself, connecting or disconnecting Google or Microsoft, connecting another device, and making an app password. A backup code works in all these places. After a right code, that device isn't asked again for one minute.
- A device connected by scanning a code, and WebDAV apps with an app password, get in without a code of their own. That is why making either one needs it.
- Every request checks the person's rights to that one file. Invites, keys and device codes are random and can expire.
- Uploaded files are never run or shown as web pages on the cloud's address, and ZIP files can't write outside their folder.

Checking uploads happens while the data is moving, so it hardly costs any time.

What you should know:

- **Files are not encrypted on the home computer's disk.** Someone who has that computer can read them. Turn on BitLocker, FileVault or LUKS there.
- The owner of the cloud runs the server, and so could read everything stored on it.
- The desktop app keeps its sign-in in your user profile. Sign lost devices out under **Settings > Devices**.
- Keep the home computer, Python and Strontium Cloud up to date.

## Backups, updates and problems

**Back up the cloud.** One computer is not a backup. Quit Strontium Cloud and copy its storage folder to another disk. **Settings > Storage folder** shows where it is. Unless you chose another one, that is `server` in a folder right beside the one of Strontium Cloud, with the same name and `Data`: `F:\Strontium Data` for `F:\Strontium`. Settings and temporary files are there too, so nothing fills up the system's disk. **Don't delete the `Data` folder: it is your cloud.** If you move or rename the program's folder, do the same with this one.

Up to version 0.0.3 the files were in `%LOCALAPPDATA%\StrontiumCloud\server` on Windows, `~/Library/Application Support/StrontiumCloud/server` on a Mac and `~/.local/share/strontium-cloud/server` on Linux. To go on with that cloud, run `./start.sh server --use-data FOLDER` once, and then move it with **Settings > Storage folder** if you like.

Files are stored under their checksums, not their names, so restore the whole folder rather than single files. To use a restored folder, run `./start.sh server --use-data FOLDER`.

**Update:** quit, download the new version over the old one (or run `git pull`), and start it again. Your files are in another folder and aren't touched.

| Problem | What helps |
| --- | --- |
| A client says it isn't the server it was set to use | The server was set up again and has a new certificate. Choose **Change server** and check it again, or build a client with a locked address again. |
| "Your files are stored in …, but that folder isn't there" | Connect the disk it is on. If its folder got another name, run `./start.sh server --use-data FOLDER`. |
| Other devices can't find the cloud | Check that both are on the same network, and allow Python through the home computer's firewall for private networks. |
| "Port 8765 is already in use" | It is already running. Look in the tray. If another program uses the port, start with another one: `./start.sh server --port 9000`. |
| The owner forgot the password | Quit it, then run `./start.sh server --reset-owner` (Windows: `start.bat server --reset-owner`). |
| Someone lost their two-factor phone or mailbox | They can use a backup code, or the owner turns it off under **Settings > People > Manage**. |
| HEIC or music doesn't play | Browsers and systems support different formats. Download the file to open it in another program. |
| A video stops again and again | Leave the quality on **Auto**, or choose a lower one. If that doesn't help either, the server's computer may be too slow to convert it: other qualities are made while you watch. |

**When something goes wrong,** look in `logs/strontium.log` in the project folder. It holds everything the start script, the app and the server printed. Passwords, setup codes, invites and share links are left out, but it does show folder names and addresses, so read it before you send it to anyone.

## What it can't do yet

- **No phone app.** Phones use the website, and a WebDAV app for automatic backup.
- **Live editing is for text, Markdown and code.** Word, Excel and PowerPoint files open as previews. To change one, edit it in a synced folder.
- Search looks inside text and Office files, but not inside PDFs or pictures.
- On the server's computer, the app is started from the project folder. The client is a normal app in a ZIP, without an installer.
- Every change is tested automatically on macOS. The built client and its updates are also tested on Windows and Linux. **Not tested yet:** the Windows start script, the tunnels with real Tailscale, Cloudflare and ngrok accounts, sign-in with real Google and Microsoft accounts, email through a real mail account such as Gmail, and real WebDAV phone apps.

## For developers

```sh
python -m venv .venv && . .venv/bin/activate
pip install -e ".[desktop,build,dev]"
pytest -n auto
python tests/check_build.py   # builds the client and starts it
ruff check .
```

| Folder | What's in it |
| --- | --- |
| `strontium/server` | FastAPI server, SQLite database, Funnel, live editing, WebDAV |
| `strontium/web` | The browser version: plain HTML, CSS and JavaScript, no build step |
| `strontium/client` | Connection, checked transfers, sync and photo backup |
| `strontium/desktop` | The PySide6 app |

[MIT license](LICENSE). `strontium/web/hls.js` is [hls.js](https://github.com/video-dev/hls.js) 1.7.5, under the Apache License 2.0.
