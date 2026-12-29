"""Keeps apart what must not mix: the copies of NOVA, and personal and commercial work.

There are three copies. Development is what you get without --env, and works in the current
folder. Testing and production each have a home of their own beside spaces.json, with their
own data, password, records and spaces. No copy opens what belongs to another.

Within a copy, personal and commercial work each have their own data and folders.

You list both in one file, which NOVA only reads. Then --space NAME uses that space alone,
and a command without --space can use neither. The rules are checked before anything is
opened. If the file can't be understood, or the two overlap, nothing runs.
"""
import contextlib
import os

from .orchestration.programs import _load

FILE = os.path.join(os.path.expanduser("~"), ".nova", "spaces.json")
NAMES = ("personal", "commercial")
DEVELOPMENT = "development"
COPIES = (DEVELOPMENT, "testing", "production")
_copy = DEVELOPMENT  # the one this process is, while a command runs
ALIA_SPACE = "personal"  # ALIA is the personal assistant


class SpaceProblem(RuntimeError):
    """The command would mix the spaces, or they are not set up properly."""


def copy():
    return _copy


@contextlib.contextmanager
def using(name):
    """Be this copy for a while. None changes nothing."""
    global _copy
    before = _copy
    _copy = name or before
    try:
        yield
    finally:
        _copy = before


def home(name=None):
    """Where a copy keeps what is not about one data folder, such as its password."""
    top, name = os.path.dirname(FILE), name or _copy
    return top if name == DEVELOPMENT else os.path.join(top, name)


def file(name=None):
    return os.path.join(home(name), os.path.basename(FILE))


def _real(path):
    return os.path.realpath(os.path.abspath(path))


def _within(path, folder):
    """Whether path is folder or somewhere below it. Both are real paths."""
    path, folder = (os.path.normcase(p).rstrip(os.sep) + os.sep for p in (path, folder))
    return path.startswith(folder)


def inside(path, folders):
    """Whether path is one of folders or somewhere below one, wherever links lead."""
    def drive(place):
        return os.path.normcase(os.path.splitdrive(os.path.abspath(place))[0])
    # Following a network path would already contact the computer it names.
    if drive(path).startswith("\\\\") and drive(path) not in map(drive, folders):
        return False
    return any(_within(_real(path), _real(folder)) for folder in folders)


def _path(value, listed):
    if (not isinstance(value, str) or not os.path.isabs(value)
            or os.name == "nt" and not os.path.splitdrive(value)[0].endswith(":")):
        raise SpaceProblem("{}: every folder must be a full path on this computer, such as "
                           "C:\\\\Work".format(listed))
    return _real(value)


def load(which=None):
    """Return a copy's ``{name: (data folder, [folders])}``, all real paths. Empty if it has
    none."""
    found, listed = {}, file(which)
    for name, space in _load(listed).items():
        if (name not in NAMES or not isinstance(space, dict) or set(space) != {"data", "folders"}
                or not isinstance(space["folders"], list) or not space["folders"]):
            raise SpaceProblem("{} may only hold {}, each with \"data\" and a list of "
                               "\"folders\"".format(listed, " and ".join(NAMES)))
        found[name] = (_path(space["data"], listed),
                       [_path(folder, listed) for folder in space["folders"]])
    if len(found) == 2:
        one, two = ([data, *folders] for data, folders in found.values())
        for a in one:
            for b in two:
                if _within(a, b) or _within(b, a):
                    raise SpaceProblem("{}: the two spaces share {}. Give each its own "
                                       "folders".format(listed, max(a, b, key=len)))
    return found


def _of_other_copies():
    """Yield ``(copy, folder, in use)`` for every folder this copy may not open."""
    for name in COPIES:
        if name != _copy:
            if name != DEVELOPMENT:  # that one's home holds the others
                yield name, _real(home(name)), os.path.isdir(home(name))
            for data, folders in load(name).values():
                for folder in (data, *folders):
                    yield name, folder, True


def choose(args, uses_folders):
    """Fill in and check every path of a command. uses_folders: it may open files in --folder,
    or in the current folder if none is given."""
    spaces, others = load(), list(_of_other_copies())
    own_data = _copy != DEVELOPMENT and args.data is None and args.space is None
    if args.env not in (None, DEVELOPMENT) and args.data is not None:
        raise SpaceProblem("the {} copy has its own data folder, so leave out --data".format(
            _copy))
    if args.space is not None:
        if args.space not in spaces:
            raise SpaceProblem("the {} space is not set up. List it in {}".format(
                args.space, file()))
        if args.data is not None:
            raise SpaceProblem("--space has its own data folder, so leave out --data")
        if args.alia is not None and args.space != ALIA_SPACE:
            raise SpaceProblem("ALIA is your personal assistant, so the {} space can't use "
                               "it".format(args.space))
        args.data, own = spaces.pop(args.space)
        for path in [*(args.folder or ()), *([args.file] if args.file is not None else ())]:
            if not any(_within(_real(path), folder) for folder in own):
                raise SpaceProblem("{} is not in a folder of the {} space".format(
                    path, args.space))
        args.folder = args.folder or own
    elif args.data is None:
        args.data = os.path.join(home(), "data") if own_data else "."
    folders = args.folder or (["."] if uses_folders else [])
    opened = [p for p in (args.data, args.file, args.alia) if p is not None] + folders
    if (spaces or any(used for *_, used in others)) and any(
            # The path as given comes first: following it would contact the computer it names.
            os.path.abspath(path).startswith("\\\\") or _real(path).startswith("\\\\")
            for path in opened):
        raise SpaceProblem("a network path could lead into one of your spaces, or to another "
                           "copy of NOVA, so it is refused")
    asked = opened + [p for p in (args.backup, args.restore) if p is not None]
    for name, folder, used in others:
        for path in asked:
            if _within(_real(path), folder):
                raise SpaceProblem("{} belongs to the {} copy of NOVA. Only --env {} can use "
                                   "it".format(path, name, name))
        for path in folders:
            if used and _within(folder, _real(path)):
                raise SpaceProblem("{} holds a folder of the {} copy of NOVA. Choose a smaller "
                                   "one with --folder".format(path, name))
    for name, (data, own) in spaces.items():  # the ones this command may not touch
        for folder in (data, *own):
            for path in asked:
                if _within(_real(path), folder):
                    raise SpaceProblem("{} belongs to the {} space. Only --space {} can use "
                                       "it".format(path, name, name))
            for path in folders:
                if _within(folder, _real(path)):
                    raise SpaceProblem("{} holds a folder of the {} space. Choose a smaller "
                                       "one with --folder".format(path, name))
    if own_data:  # a restore makes the data folder itself
        os.makedirs(args.data if args.restore is None else home(), mode=0o700, exist_ok=True)
