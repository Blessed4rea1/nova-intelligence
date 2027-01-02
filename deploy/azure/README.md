# A demo of NOVA in Azure

This makes one Windows server, installs NOVA on it, and lets you show the dashboard, an update and a return to the release before. Then you delete it all.

**Use made-up data only.** Azure and anyone who can open your Azure account can read what is on the server. Your own NOVA stays on your computer, and nothing here touches it.

**Not tried in Azure yet.** The scripts are tested with a stand-in for Azure, and the installation on real Windows. Expect the first real run to need attention, and delete the demo if something looks wrong.

## What it costs
Checked in December 2026 for UK South, in pounds, before any VAT. The script uses Denmark East unless you say otherwise, and on 1 January 2027 Azure's price list had no price for this server there. Look it up in the [calculator](https://azure.microsoft.com/pricing/calculator) first. Student credit pays for it first. The script looks up the server's price again and asks before it makes anything.

| Part | While it runs | While it is stopped |
|---|---|---|
| Server, `Standard_B2as_v2`, 2 processors and 8 GB of memory | £0.0718 an hour, about £1.72 a day | nothing |
| Its disk, 128 GB | about £8 a month | the same |
| Its internet address, which it needs to reach out | about £3 a month | the same |
| Bastion Developer, the way to its desktop | free | free |

A demo of one day costs about £2. A forgotten one costs about £63 a month.

- **Only `delete` ends all costs.** `stop` ends the server's own cost. Shutting down Windows on the server ends nothing.
- **A budget only sends an email.** It doesn't stop spending. Set one anyway, in the portal under Cost Management.
- **Azure for Students** gives $100 for a year, without a card, to full-time students who prove it with their school's email address. When the credit is used up, Azure switches the subscription off unless you choose to pay. It is a separate check from GitHub Education. See [the offer](https://azure.microsoft.com/free/students/).
- **It is for learning, teaching, research that isn't commercial, and demos of those.** Don't run a business on it. That needs a paid subscription and a review of its own.

## Before you start
1. Sign in at [portal.azure.com](https://portal.azure.com) with your own account. Look under **Subscriptions** at which one you will use and how much credit is left.
2. Get two releases, so that you can show an update: `nova-0.1.0.zip` and a newer one. [Let GitHub build them](../../docs/DEPLOYMENT.md#build-a-release-on-github), or run `python -m nova_intelligence.releases pack FOLDER` in the project for each version. The scripts here stay the same for both.
3. In the portal, open **Cloud Shell**, choose **PowerShell**, and **No storage account required**. Upload `nova-demo.ps1`, `install.ps1` and both releases with its **Manage files** menu. Cloud Shell forgets them when it closes.

## Make it
```powershell
./nova-demo.ps1 deploy -File ./nova-0.1.0.zip
```

It shows the subscription and the price, and makes nothing until you type `yes`. Azure then asks you to choose a password for the server's account, `novademo`. Don't use one you use elsewhere. It takes about ten minutes.

It first checks that your subscription offers that size in that region, and stops before making anything if not. Then try another with `-Size` or `-Location`. Azure for Students also allows only a few regions, which the script doesn't check. If Azure refuses the region, delete what was made. Choose a **Windows** size with at least 4 GB.

## Show it
1. In the portal, open the server `nova-demo`, then **Connect**, then **Bastion**. Sign in as `novademo`. The desktop opens in your browser.
2. On the server, open PowerShell and run `C:\nova-demo\install.ps1`. It installs Python and then NOVA, in testing first and then in production.
3. Start NOVA with the two lines it shows, choose a dashboard password, and add something made up under **Remember**.
4. For answers, NOVA needs a local model. Get Ollama from [ollama.com](https://ollama.com/download/windows) on the server, run `ollama pull qwen2.5-coder:1.5b`, and add `--model qwen2.5-coder:1.5b` when you start NOVA. That one may also be used commercially, unlike the 3B model NOVA uses by default. It is smaller, so its answers are weaker, and it is slow on this server.

## Update it, and go back
In Cloud Shell:

```powershell
./nova-demo.ps1 send -File ./nova-0.2.0.zip
```

On the server, stop the dashboard with Ctrl+C, then:

```powershell
C:\nova-demo\install.ps1
C:\nova-demo\install.ps1 -Back
```

The first installs the newer release, the second returns to the one before. NOVA backs up its data and tries the release on a copy of it each time. Your made-up note is still there after both. `python -m nova_intelligence.releases list` shows which release each copy runs.

## Switch it off
```powershell
./nova-demo.ps1 stop
./nova-demo.ps1 start
./nova-demo.ps1 status
./nova-demo.ps1 delete
```

- **`stop`** is for a break. Azure also turns the server off each day at 22:00 UTC, or at the time you gave with `-ShutdownAt 1830`. After that, check with `status` that it says **VM deallocated**. If it says only "stopped", the server still costs money, so run `stop`.
- **`delete`** shows everything it will delete, and asks you to type `delete`. It can't be undone. Afterwards, check that the group `nova-demo` is gone from the portal, and look at Cost Management a day or two later.
- **If Cloud Shell was closed**, upload `nova-demo.ps1` again. Or, in the portal, open the resource group `nova-demo` and choose **Delete resource group**.

## What this is not
A demo is not production. It has one server and no backup elsewhere, Windows updates are left to Azure's defaults, and it has no agreement for business use. Before NOVA LINKS MEDIA LTD runs NOVA for customers, it needs a paid subscription, a model whose licence allows it, backups in another place, and a review of the [threat model](../../docs/THREAT_MODEL.md).
