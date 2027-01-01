"""python -m nova_intelligence "your request" [--file FILE | --read FILE | --edit FILE]
python -m nova_intelligence --test FILE
python -m nova_intelligence --undo
python -m nova_intelligence --defend FOLDER
python -m nova_intelligence --operate "your question"
python -m nova_intelligence --web ADDRESS "your question"
python -m nova_intelligence --remember "something about you" | --recall "your question"
python -m nova_intelligence --memories | --forget NUMBER
python -m nova_intelligence --connect [PROGRAM] | --use PROGRAM "your request"
python -m nova_intelligence --do "a job of several steps"
python -m nova_intelligence --status | --verify
python -m nova_intelligence --backup FOLDER | --restore BACKUP --data NEW_FOLDER
python -m nova_intelligence --alia PATH_TO_ALIA "your question"
python -m nova_intelligence --dashboard [--outside NAME]
python -m nova_intelligence --cloud setup | status | off
python -m nova_intelligence "your request" --mode azure | hybrid

Suggests an agent, runs nothing until you confirm or change it, then shows the
answer with Critic's label. It uses the local Ollama model unless you say otherwise.

With --read, NOVA opens the file itself, once you approve it, and Document Reader
answers from it. Unlike --file, the file can be longer than the model can take.

With --edit, the model rewrites a small file, and NOVA shows every changed line and
saves it only if you approve. --undo puts the file back the same way.

With --test, the model writes tests for a Python file, and NOVA runs them in a sandbox
if you approve.

With --defend, NOVA looks for known weaknesses in one project folder of yours, without a
model. It can fix the simplest ones. You approve each change, and it then checks again.

With --operate, the model picks one command from a short fixed list, such as Git's status
or the free disk space, and NOVA runs it if you approve. None of them changes anything.

With --web, NOVA fetches the one public page you name, once you approve it, and Researcher
answers from it. It follows no links, and asks again if the page moved to another site.

With --remember, NOVA saves your exact words if you approve. --recall answers from them,
--memories lists them and --forget deletes one if you approve. They stay on this computer.

With --connect, NOVA starts an MCP program you listed in nova_programs.json and shows you
its tools. With --use, the model picks one of them and NOVA uses it. Each asks you first.

With --do, NOVA suggests up to five steps and runs them only once you accept the whole list,
or type your own. They only look and write answers, and opening a file or page still asks.

With --backup, NOVA copies its own data to a new folder and proves that the copy can be
restored. --restore puts one into a new folder. Neither changes or overwrites anything.

With --space personal or --space commercial, a command uses only that space's own data and
folders. You set them up in a file, and then no command without --space can use either.

With --alia, NOVA starts the sandbox copy of ALIA, asks for its password, and passes on
your questions until you press Enter alone. Then it logs out and stops ALIA.

With --dashboard, NOVA shows a page in your browser, on this computer only. You choose its
password the first time. It shows what NOVA did and whether it is well, and you can ask it
things there. It may open files only in the folders you name with --folder. With --outside,
your other devices can reach it too, through a connection service you run yourself. Each
sign-in then also takes a code from an authenticator app.

With --mode azure, a request goes to a paid model in your own Azure account, which you set up
with --cloud setup. You see the exact text and its highest cost first, every time. With --mode
hybrid, only the agents you listed do that, and the others stay local. A mode lasts for one
command, and NOVA never changes model by itself. For now NOVA sends only its own made-up test
questions.
"""

import argparse
import getpass
import sys

from nova_intelligence import cloud, releases, spaces
from nova_intelligence.actions import ALL, NEWEST, Problem, User, printable, run
from nova_intelligence.dashboard import outside, server, signin
from nova_intelligence.orchestration import ask_at_terminal
from nova_intelligence.providers import OllamaProvider


def second_step():
    """The check of the codes, set up first if this copy has none."""
    if not outside.is_set():
        key = outside.new_key()
        print("Other devices need a second step to sign in. In an authenticator app on your "
              "phone, add an account by typing this key, as time-based with 6 digits:\n\n    {}\n"
              "\nAnyone with this key can make your codes. Don't photograph or send it, and clear "
              "this window afterwards.".format(outside.shown(key)))
        outside.save(key, getpass.getpass("The code the app shows (hidden): ").strip())
        print("Saved. If you lose the phone, delete {} and set it up again.".format(
            outside.path()))
    return outside.Second(outside.load())


def show_dashboard(args, provider):
    if args.request is not None:
        raise Problem("--dashboard takes no request")
    name = outside.name(args.outside) if args.outside is not None else None
    if not signin.is_set():
        print("Choose a password for the dashboard, with at least {} characters. Don't use one "
              "you use elsewhere.".format(signin.MIN_LENGTH))
        password = getpass.getpass("New dashboard password (hidden): ")
        if getpass.getpass("The same again (hidden): ") != password:
            raise Problem("the two were not the same, so no password was set")
        signin.set_password(password)
        print("Saved. If you forget it, delete {} and choose a new one.".format(signin.path()))
    second = second_step() if name else None
    try:
        found = server.Dashboard(provider, args.data, args.space, folders=args.folder,
                                 port=server.PORTS[spaces.copy()], outside=name, second=second)
    except OSError as exc:
        raise Problem("the dashboard can't use {}:{}. Another NOVA may be showing it. If not, "
                      "another program has taken its address, so don't type your password "
                      "there".format(server.HOST, server.PORTS[spaces.copy()])) from exc
    with found:
        return server.run(found)


class Terminal(User):
    """The person at the keyboard."""

    def __init__(self, ask):
        self.ask = ask

    def say(self, text):
        print(text, flush=True)

    def problem(self, text):
        print("error: {}".format(text), file=sys.stderr)

    def secret(self, prompt):
        return getpass.getpass(prompt)

    def approve(self, request):
        return ask_at_terminal(request, self.ask)

    def dashboard(self, args, provider):
        return show_dashboard(args, provider)


def main(argv=None, ask=input, provider=None):
    parser = argparse.ArgumentParser(
        prog="python -m nova_intelligence",
        description="Ask NOVA. It suggests an agent and runs it only after you confirm.")
    parser.add_argument("request", nargs="?", help="asked for if you leave it out")
    files = parser.add_mutually_exclusive_group()
    files.add_argument("--file", help="a UTF-8 text file to work on, such as code or a table")
    files.add_argument("--read", metavar="FILE",
                       help="a document to answer from. NOVA opens it after you approve")
    files.add_argument("--edit", metavar="FILE",
                       help="a small file to change. You see every changed line first")
    files.add_argument("--undo", nargs="?", const=NEWEST, metavar="CHANGE",
                       help="put a file back as it was before a change (default: the newest)")
    files.add_argument("--test", metavar="FILE",
                       help="a small Python file to write tests for and run in a sandbox")
    files.add_argument("--defend", metavar="FOLDER",
                       help="look for known weaknesses in a project of yours. You approve each "
                            "fix")
    files.add_argument("--operate", action="store_true",
                       help="answer from one command that only looks, such as Git's status or "
                            "the free disk space. You see the exact command first")
    files.add_argument("--web", metavar="ADDRESS",
                       help="a public web page to answer from. NOVA opens it after you approve")
    files.add_argument("--remember", action="store_true",
                       help="save your exact words in NOVA's memory, after you approve")
    files.add_argument("--recall", action="store_true",
                       help="answer from what NOVA remembers")
    files.add_argument("--memories", action="store_true", help="list what NOVA remembers")
    files.add_argument("--forget", type=int, metavar="NUMBER",
                       help="delete one memory for good, after you approve")
    files.add_argument("--connect", nargs="?", const=ALL, metavar="PROGRAM",
                       help="start an MCP program you listed and review its tools (default: "
                            "show which are listed)")
    files.add_argument("--use", metavar="PROGRAM",
                       help="have the model pick one of a program's tools. You see the exact "
                            "input first")
    files.add_argument("--do", action="store_true",
                       help="do a job of up to five steps. You see and accept them all first")
    files.add_argument("--status", action="store_true",
                       help="show whether the local model is ready and how its last tasks went")
    files.add_argument("--verify", action="store_true",
                       help="check every record NOVA keeps and list what it did. Changes "
                            "nothing")
    files.add_argument("--backup", metavar="FOLDER",
                       help="copy NOVA's own data into a new folder inside this one, and prove "
                            "that the copy can be restored")
    files.add_argument("--restore", metavar="BACKUP",
                       help="put a backup into the new folder named with --data")
    files.add_argument("--alia", metavar="FOLDER",
                       help="ask the sandbox copy of ALIA, given your ALIA project folder. You "
                            "type its password at a hidden prompt")
    files.add_argument("--dashboard", action="store_true",
                       help="show NOVA in your browser, on this computer only, after you sign in")
    files.add_argument("--cloud", choices=("setup", "status", "off"),
                       help="sign in to your Azure resource for about an hour, show what was "
                            "spent, or delete the sign-in")
    parser.add_argument("--mode", choices=cloud.MODES, default=cloud.LOCAL,
                        help="where the model for this one request runs (default: local). "
                             "azure costs money and asks each time")
    parser.add_argument("--outside", metavar="NAME",
                        help="with --dashboard: answer your other devices at https://NAME, "
                             "which a connection service on this computer passes on. Each "
                             "sign-in then takes a code too")
    parser.add_argument("--folder", action="append",
                        help="where --read, --do, --edit, --undo, --test and --dashboard may "
                             "look, or the Git project for --operate (default: the current "
                             "folder). Repeat it for more")
    parser.add_argument("--model", default="qwen2.5-coder:3b", help="a model Ollama has")
    parser.add_argument("--data", metavar="FOLDER",
                        help="where nova_tasks.db, nova_router.db, nova_memory.db and "
                             "backups are kept (default: the current folder)")
    parser.add_argument("--space", choices=spaces.NAMES,
                        help="use only this space's own data and folders, instead of --data")
    parser.add_argument("--env", choices=spaces.COPIES,
                        help="which copy of NOVA to use. Testing and production each have their "
                             "own data, password and address (default: development, which uses "
                             "--data)")
    args = parser.parse_args(argv)
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):  # an old console can't show every character
            stream.reconfigure(errors="backslashreplace")
    try:
        releases.hand_over(args.env, argv)
    except (releases.ReleaseProblem, OSError) as exc:
        Terminal(ask).problem(printable(str(exc)))
        return 2
    return run(args, Terminal(ask), provider or OllamaProvider(args.model, temperature=0))


if __name__ == "__main__":
    sys.exit(main())
