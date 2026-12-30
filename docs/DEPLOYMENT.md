# Deployment

How to run NOVA for real work: on your own computer, at no cost, with a way back. [The picture](ARCHITECTURE.md#production) shows how the parts fit together.

**Built and tested, but not yet used for real:** releases, encrypted backups, monitoring, access from other devices, and the Azure demo. Expect the first use of each to need some attention.

## Set up production

Do these in order. Each step links to its details below.

1. **Run the tests**, then make a release: [`releases make`](#update-testing-and-production-with-releases), or let [GitHub build it](#build-a-release-on-github).
2. **Try it in testing**, with made-up data: `releases use 0.1.0 --env testing`.
3. **Give it to production**: `releases use 0.1.0 --env production`.
4. **Bring your data over**, if you have some, [by a backup and a restore](#keep-development-testing-and-production-apart). Do this before you use production for the first time, because a restore needs a folder that doesn't exist yet.
5. **Start it**: `python -m nova_intelligence --dashboard --env production`.
6. **Set up [encrypted backups](#keep-encrypted-backups-off-this-computer)** to another drive or a cloud folder, and check that one opens.
7. **Turn on [monitoring](#be-told-when-something-is-wrong)**, and try the notification.
8. **Practise going back** in testing: `releases back --env testing`. That needs two releases.

What stays off unless you turn it on: scheduled backups, monitoring, [access from other devices](#open-the-dashboard-from-your-other-devices) and Azure.

## Keep development, testing and production apart
```bash
python -m nova_intelligence --dashboard --env production
```

There are three copies of NOVA, so that trying something out can't touch your real notes and records:

| Copy | For | Where it keeps its data | Dashboard |
|---|---|---|---|
| `development` | Working on NOVA itself. You get it without `--env` | The current folder, or `--data` | `http://127.0.0.1:8642/` |
| `testing` | Trying a new version, with made-up data | `.nova\testing\data` in your user folder | `http://127.0.0.1:8643/` |
| `production` | Your real work | `.nova\production\data` in your user folder | `http://127.0.0.1:8644/` |

- **Each has its own** notes, records, dashboard password, log of commands and [spaces](USING.md#keep-personal-and-commercial-work-apart). NOVA makes the folder the first time you use a copy. For testing and production, `spaces.json` goes in the copy's own folder, such as `.nova\production\spaces.json`.
- **No copy opens another's folders**, whichever way you name them, and that includes the folders of its spaces. If a copy's `spaces.json` has a mistake, no copy runs until you correct it.
- **Once a copy exists, `--folder` can't be a folder that holds it**, such as your whole user folder. Name a smaller one.
- **To start production with the data you have now**, back that up and restore it there. This copies it and leaves the original alone:

```bash
python -m nova_intelligence --backup E:\backups --data FOLDER
python -m nova_intelligence --env production --restore E:\backups\nova-backup-20261229-153000
```

- **A backup of testing or production goes back only to its own copy**, so private data doesn't end up in a test, nor made-up data in your real work. Backups from before 30 December 2026 don't say which copy they are from, and count as development.
- The page and each command that uses `--env` say which copy they are.
- Testing and production run the code of the folder you are in, until you give them a [release](#update-testing-and-production-with-releases).

This guards against mistakes. It is not a wall: whoever uses your Windows account can open all three. The separate `cie`, `routing`, `quality` and `key_check` commands know nothing of the copies and use the files you name, or the current folder. ALIA has one sandbox, which all copies share.

## Update testing and production with releases
A release is a numbered copy of NOVA's code that never changes. Once production has one, your work on NOVA can't break it.

```bash
python -m nova_intelligence.releases make
python -m nova_intelligence.releases use 0.1.0 --env testing
python -m nova_intelligence.releases use 0.1.0 --env production
python -m nova_intelligence.releases list
python -m nova_intelligence.releases back --env production
```

- **`make`** copies the code that is committed in Git to `.nova\releases`, and refuses if anything is not committed. The number is `__version__` in `nova_intelligence/__init__.py`, so change that and commit it before each new release. `make` doesn't run the tests, so do that first, or [let GitHub build the release](#build-a-release-on-github).
- **`use`** updates a copy in this order: it backs up all the copy's data, tries the release on a throwaway copy of that data, and only then switches. If a step fails, nothing changes. The trial starts the release, reads the notes, writes to the task log and checks every record. It doesn't use the model.
- **Production takes only a release that testing uses or used.** A release you went `back` from in testing doesn't count.
- **`back`** returns to the release before, after the same backup and trial, and keeps your newer notes. If the older release can't work with today's data, NOVA says so and changes nothing. Add `--restore-data` to also put back the data from just before the update. What was there since is set aside in a folder beside it, not deleted.
- **After that, `--env production` runs that release**, not the code of the project folder you start it from. `--env testing` runs its own. NOVA checks the release's fingerprints each time. If a file is missing, changed or added, it refuses to run, and never uses other code instead.
- **Stop that copy's dashboard first.** NOVA refuses to update a copy while its dashboard is open.
- **If your work in the project folder breaks NOVA itself**, start from a release: go to `.nova\releases\0.1.0` in your user folder and use the same commands there.

The backups are in `.nova\production\backups` and `.nova\testing\backups`, on the same drive and not encrypted, so also keep [encrypted ones](#keep-encrypted-backups-off-this-computer) elsewhere. NOVA never deletes them, nor old releases. They leave out what [`--backup`](USING.md#back-up-novas-data) leaves out, the dashboard password, the log of commands and `spaces.json`, none of which an update changes. `--alia` works only from the project folder, not from a release. Like every fingerprint here, these show damage, but someone who can change both a file and its fingerprint can hide it.

## Build a release on GitHub
GitHub can run all the tests on a clean computer and build the release only if they pass. It never does so by itself:

1. Merge the new `__version__` into `main`.
2. On GitHub, open **Actions**, choose **Release**, then **Run workflow** on `main`. It takes about 12 minutes.
3. Update your project folder with `git pull`, and download `nova-VERSION.zip` from **Releases** on GitHub.
4. Take it in, then try it in testing first, as [above](#update-testing-and-production-with-releases):

```bash
python -m nova_intelligence.releases add Downloads\nova-0.1.0.zip
```

- **`add` doesn't trust the file.** Its code must be part of `main` on GitHub, as your project last saw it, and every file must be exactly as in your own Git. Otherwise nothing is added.
- **A number is published once.** If it is taken, the build stops before the tests.
- **It uses your GitHub Actions minutes**, like the tests on each pull request. Each file stays on GitHub, where only people who can see the project can download it.
- GitHub never reaches your computer. Nothing is installed until you add it and choose `use`.

## Show NOVA on a server in Azure
[deploy/azure](../deploy/azure/README.md) has a script and instructions for a temporary demo with made-up data: what it costs, how to make it, update it, go back and delete it. Nothing is made until you run it with your own Azure account. It isn't a place for real or commercial work.

## Keep encrypted backups off this computer
```bash
python -m nova_intelligence.offsite setup --env production --to FOLDER
python -m nova_intelligence.offsite run --env production
python -m nova_intelligence.offsite check FILE
python -m nova_intelligence.offsite schedule --env production --at 19:00
```

`FOLDER` can be on another drive, or a folder that Google Drive or OneDrive copies to the internet. Nothing is set up or scheduled until you use these commands.

- **`setup`** asks you to choose a password. **Without it nobody can open these backups, not even you.** Keep it somewhere other than this computer, such as a password manager.
- **`run`** makes the backup now, and puts it in the folder as one encrypted file. It holds an ordinary [backup](USING.md#back-up-novas-data), which was restored and checked first, and the copy's settings: the log of commands, the dashboard's password hash, the list of spaces and which release it uses. The file is read back and decrypted before it counts.
- **`check FILE`** asks for the password, opens the file in a throwaway folder and restores it there. Do this after the first backup, and now and then, on another computer if you can.
- **`schedule`** has Windows do `run` every day, as you and without a window, while you are signed in. If the computer was off or asleep, it runs once you are back. `unschedule` stops it. If you move the project folder, do both again.
- **Personal and commercial data go in separate files.** If one fails, the others are still made.
- **Old files are never deleted**, so delete them yourself when there are too many. Notes you delete later stay in older files.

To get your data back, on this computer or another Windows computer with NOVA:

```bash
python -m nova_intelligence.offsite open FILE --to NEW_FOLDER
```

It asks for the password, puts everything in the new folder, and shows the `--restore` command for the data. The settings are in `NEW_FOLDER\settings`, for you to copy back if you want them. The new folder is not encrypted, so delete it afterwards.

The encryption is AES-256 in GCM mode, done by Windows, with a key made from your password by scrypt. NOVA keeps the key so that the schedule needs no password, encrypted for your Windows account. The date and the names of the copy and space can be seen in a file's name. Leave out `--env` to back up development, and name its folder with `--data` at `setup`.

## Be told when something is wrong
```bash
python -m nova_intelligence.monitor check --env production
python -m nova_intelligence.monitor try-alert
python -m nova_intelligence.monitor schedule --env production
```

- **`check`** looks at everything a copy keeps, in both spaces, and changes nothing: whether its records were changed or damaged, the disk, the encrypted backups, wrong passwords, and the files of its release.
- **`try-alert`** shows a Windows notification, so you know that they reach you.
- **`schedule`** has Windows look every hour while you are signed in, or every `--minutes` you choose. `unschedule` stops it. Nothing is scheduled until you use this.

You get a notification for each new problem, and one a day while it lasts: a changed or damaged record or release, less than 2 GB free, an [encrypted backup](#keep-encrypted-backups-off-this-computer) that failed or is over two days old, or 5 wrong passwords in a day. It says what is wrong, but shows none of your data, as others may see your screen. If Ollama isn't running, `check` shows it, but you get no notification.

Monitoring can't tell you that it stopped itself, or that the computer is off. The dashboard's Records page shows when it last looked. Windows can also hold notifications back, for example with Focus assist.

## Open the dashboard from your other devices
This is off unless you turn it on, each time you start the dashboard:

```bash
python -m nova_intelligence --dashboard --outside my-pc.example.ts.net
```

NOVA itself still answers only this computer. You also need a **connection service** on this computer. It gives you an address starting with `https://`, encrypts the connection, and passes requests on to `127.0.0.1:8642`, or the [port of another copy](#keep-development-testing-and-production-apart). NOVA doesn't install, start or change one, and you don't need to open anything in your router or firewall.

1. Set up the service, and give NOVA the name it shows, without `https://`. It must pass that name on unchanged. With [Tailscale](https://tailscale.com/kb/1312/serve) the command is `tailscale serve 8642`, which works until you press Ctrl+C.
2. The first time, NOVA shows a key to type into an authenticator app on your phone, and asks for the code the app then shows.
3. Open the `https://` address on your phone, or on this computer. While `--outside` is on, `http://127.0.0.1:8642/` is refused.

- **Each sign-in takes the password and a new code.** A code works once.
- **The limits are tighter.** After three wrong tries you wait a minute, then longer, up to an hour. You are signed out after 10 minutes without use, and after 4 hours.
- **Whoever signs in can do what you can do on the page**, including approving changes to files.
- **If you lose the phone**, delete `.nova\second.json` in your user folder and set it up again. Each copy has its own, and backups leave it out.
- **To turn it off**, stop the dashboard and the service.

| Service | Who can reach the sign-in page | Cost and terms, checked in December 2026 |
|---|---|---|
| [Tailscale](https://tailscale.com/pricing) | Only devices in your own private network. Don't use its Funnel, which opens it to everyone | Free for non-commercial use only. For a business, from $8 per user a month |
| [Cloudflare Tunnel](https://developers.cloudflare.com/cloudflare-one/applications/configure-apps/self-hosted-public-app/) | Everyone on the internet, unless you add its access rules | Needs your own domain. Read its terms before business use |

Check the terms again before you use one, above all for a business.
