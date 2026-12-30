# Contributing to micmute

Thanks for taking the time to help! Bug reports, questions, documentation fixes
and code are all welcome, and first-time contributors are too.

## Reporting a problem

Open an [issue](https://github.com/Vasilis414/micmute/issues) with the command you ran, what you expected, what
happened instead, and your operating system and Python version.

## Working on the code

```sh
git clone https://github.com/Vasilis414/micmute.git
cd micmute
python -m venv .venv
source .venv/bin/activate    # Windows: .venv\Scripts\activate
python -m pip install -e ".[test]"
python -m pytest
```

Tests never touch real audio: command runners and the Windows COM object are faked,
so the whole suite runs on any system. If you can try a change on real hardware,
please say in the pull request which system and audio setup you used.

## Pull requests

- Keep each pull request to one topic, and add a test for changed behaviour.
- Stay compatible with Python 3.9 and avoid new required dependencies.
- For anything large, open an issue first so we can agree on the direction.

Especially useful: reports from audio setups that do not work, and new backends (see `Backend` in `src/micmute/backends.py`).
