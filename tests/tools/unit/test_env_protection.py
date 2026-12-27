"""Check that the command guard blocks accidental password disclosure."""

import json
import subprocess
from pathlib import Path

import pytest

HOOK = Path(__file__).resolve().parents[3] / "scripts/protect-env-files.sh"


def exit_code(tool: str, **tool_input: str) -> int:
    call = json.dumps({"tool_name": tool, "tool_input": tool_input})
    return subprocess.run(
        ["bash", str(HOOK)], input=call, text=True, capture_output=True, check=False
    ).returncode


@pytest.mark.parametrize(
    ("tool", "tool_input"),
    [
        ("Read", {"file_path": r"C:\work\project\.env"}),
        ("Read", {"file_path": "/work/project/.env.local"}),
        ("Edit", {"file_path": "/work/project/.env", "old_string": "a", "new_string": "b"}),
        ("Grep", {"pattern": "KEY", "path": ".env"}),
        ("Grep", {"pattern": "KEY", "glob": ".env*"}),
        ("Grep", {"pattern": "KEY", "glob": "{.env,docker-compose.yml}"}),
        ("Grep", {"pattern": "KEY", "glob": "**/.env"}),
    ],
)
def test_opening_or_searching_the_file_is_blocked(tool, tool_input):
    assert exit_code(tool, **tool_input) == 2


@pytest.mark.parametrize(
    "command",
    [
        "cat .env | head",
        "cat .env*",
        "cat ./.env.production",
        "cd project; grep PASSWORD ./.env",
        r"grep 'A\|B' .env",
        "sed 's/a/b/;s/c/d/' .env",
        "cp .env /tmp/x",
        "cp .env.example a && cp .env b",
        ". ./.env; echo $AIRFLOW_ADMIN_PASSWORD",
        "set -a; source .env; set +a",
        "while read l; do echo $l; done < .env",
        "cat <.env",
        "F=.env; cat $F",
        "for f in .env*; do cat $f; done",
        "find . -name '.env' | xargs cat",
        "find . -name .env -exec cat {} +",
        "cat $(ls -a .env*)",
        "grep KEY `find . -name .env`",
        "find . -name .env | while read f; do cat $f; done",
        "bash -c 'cat .env'",
        "echo $(cat .env)",
        'echo "$(cat .env)"',
        "echo `cat .env`",
        "python -c \"print(open('.env').read())\"",
        "python - <<'E'\nprint(open('.env').read())\nE",
        "docker run --rm -v $PWD/.env:/x alpine cat /x",
        "bash <<'E'\ncat .env\nE",
        "grep -v KEY .env",
        "grep -eKEY .env",
        "git show HEAD:.env",
        "git commit -F .env",
        "git commit --file=.env",
        "git tag -a v1 -F '.env'",
        "gh gist create .env",
        "gh release upload v1 .env",
        "gh secret set -f .env",
        "gh api repos/x/y/issues -F body=@.env",
        "gh pr create --title x --body-file .env",
        "gh issue create --title 'About .env' -F .env",
        "gh pr create --title x --body-file 'C:/my work/.env'",
        "gh issue comment 1 --body-file=.env",
        'gh pr create -T ".env"',
        'gh pr create --body "$(cat .env)"',
        "git diff --no-index /dev/null .env",
        "rm .env",
    ],
)
def test_a_command_that_could_show_or_lose_the_file_is_blocked(command):
    assert exit_code("Bash", command=command) == 2


@pytest.mark.parametrize(
    "command",
    [
        r"Get-Content .\.env",
        "gc .env | Select-String KEY",
        "Select-String -Path .env -Pattern KEY",
        "[IO.File]::ReadAllText('.env')",
        "Get-ChildItem -Recurse | Select-String PASSWORD",
        "Get-ChildItem .env | Get-Content",
    ],
)
def test_the_same_in_powershell_is_blocked(command):
    assert exit_code("PowerShell", command=command) == 2


@pytest.mark.parametrize(
    "command",
    [
        "docker compose config",
        "docker compose --profile jobs config | grep PASSWORD",
        "docker compose -f docker-compose.yml config --format json",
        "docker compose config --environment",
        "docker compose exec -T grafana env",
        "docker compose exec grafana printenv GF_SECURITY_ADMIN_PASSWORD",
        "docker exec benefits-lakehouse-trino-1 sh -c 'env | sort'",
        "docker compose run --rm --entrypoint env tools-job",
        "docker compose --profile dev run --rm tools-job env",
        "docker compose --profile jobs --profile dev run --rm tools-job sh -c 'env | sort'",
        "docker compose exec -T grafana sh -c 'echo dev ; env | sort'",
        "docker run --rm --env-file .env alpine env",
        "docker compose exec trino cat /proc/1/environ",
        "docker inspect benefits-lakehouse-trino-1",
        "docker container inspect benefits-lakehouse-trino-1 | head",
        "docker inspect --format '{{json .Config}}' benefits-lakehouse-trino-1",
        "docker inspect -f '{{.Config.Env}}' benefits-lakehouse-trino-1",
        "grep -r PASSWORD= .",
        "grep -rn PASSWORD=",
        "grep -Rin password ./",
        "rg -uu PASSWORD",
    ],
)
def test_other_ways_to_the_same_passwords_are_blocked(command):
    assert exit_code("Bash", command=command) == 2


@pytest.mark.parametrize(
    ("tool", "tool_input"),
    [
        ("Read", {"file_path": "/work/project/.env.example"}),
        ("Read", {"file_path": "/work/src/environment.py"}),
        ("Grep", {"pattern": r"\.env", "path": "docs"}),
        ("Grep", {"pattern": "KEY", "glob": "!.env*"}),
        ("Grep", {"pattern": "KEY", "glob": "*.py"}),
        ("Write", {"file_path": "docs/a.md", "content": 'Never read .env files. {"path": ".env"}'}),
    ],
)
def test_other_files_are_allowed(tool, tool_input):
    assert exit_code(tool, **tool_input) == 0


@pytest.mark.parametrize(
    "command",
    [
        "cat .env.example",
        "docker compose --env-file .env up -d",
        "docker compose --env-file=.env --profile jobs run --rm tools-job",
        "test -f .env && echo there",
        "if [ ! -f .env ]; then echo missing; fi",
        "ls -la .env*",
        "Test-Path .env",
        "if (-not (Test-Path .env)) { 'missing' }",
        "git check-ignore .env",
        "git commit -m 'type the name of .env here, or cat .env'",
        'git commit -am "Never read \\".env\\" again"',
        "git commit -m @'\nNever read .env.\nIt holds passwords.\n'@",
        "git commit -F - <<'E'\nNever read .env files.\nE",
        "gh pr create --title 'Protect .env' --body \"It can't be read: .env\"",
        "gh issue comment 1 -b 'The hook stops cat .env'",
        "gh pr list",
        "echo 'Your passwords are in .env'",
        "grep -r TODO src",
        r"git status --short | grep -v '\.env'",
        "ls -a | grep -viE '^.env'",
        "python - <<'E'\nprint('The password is in .env')\nE",
        "grep -rn 'mem_limit' . --include=*.yml",
        "grep -rn PASSWORD . --exclude='.env*'",
        "find . -type f -not -name '.env*' | xargs grep TODO",
        "cat > docs/a.md <<'E'\nNever open .env files.\nE",
        "docker compose config --quiet",
        "docker compose config -q && echo valid",
        "docker compose config --services",
        "docker compose --profile jobs config --images",
        "docker compose logs airflow-scheduler | grep config",
        "docker compose exec -T platform-db psql -c 'SELECT 1'",
        "docker compose exec -e TZ=UTC capture python --version",
        "docker compose --profile dev run --rm dev bash -c 'env | sort'",
        "docker inspect --format '{{.State.Status}}' benefits-lakehouse-trino-1",
        "docker inspect -f '{{.HostConfig.Memory}}' benefits-lakehouse-trino-1",
        "docker network inspect benefits-lakehouse",
        "docker image inspect benefits-lakehouse/trino",
        "Get-ChildItem src -Recurse -Filter *.py | Select-String TODO",
        ".\\run.cmd status",
    ],
)
def test_everyday_commands_are_allowed(command):
    assert exit_code("Bash", command=command) == 0
    assert exit_code("PowerShell", command=command, description="Looks at .env and cat .env") == 0


IN = "docker compose exec capture"


@pytest.mark.parametrize(
    "command",
    [
        f"{IN} python3 -c 'import os; print(dict(os.environ))'",
        f'{IN} python -c "import os; print(os.environ)"',
        f"{IN} python -c 'import os, json; print(json.dumps(os.environ.copy()))'",
        f"{IN} python -c 'from os import environ; [print(k, v) for k, v in environ.items()]'",
        f"{IN} python -c 'import os\nfor k in os.environ: print(k, os.environ[k])'",
        f"{IN} python -c 'import os; print({{**os.environ}})'",
        f"{IN} python - <<'E'\nimport os\nprint(sorted(os.environ.values()))\nE",
        f"{IN} python - <<E\nimport os\nprint(dict(os.environ))\nE",
        "docker exec -i benefits-lakehouse-capture-1 python -c 'import os; print(vars(os.environ))'",
        "docker compose --profile jobs run --rm --entrypoint python tools-job -c 'import os; print(os.environ)'",
        f"{IN} bash -c 'export -p'",
        f"{IN} bash -c 'declare -x | sort'",
        f"{IN} awk 'BEGIN {{ for (k in ENVIRON) print k, ENVIRON[k] }}'",
        f"{IN} perl -e 'print %ENV'",
    ],
)
def test_a_program_that_prints_all_settings_of_a_container_is_blocked(command):
    assert exit_code("Bash", command=command) == 2
    assert exit_code("PowerShell", command=command) == 2


@pytest.mark.parametrize(
    "command",
    [
        f"{IN} python -c 'import os; print(os.environ[\"LANDING_BUCKET\"])'",
        f'{IN} python -c \'import os; print(os.environ.get("CODE_VERSION", "none"))\'',
        f"{IN} python -c 'import os; print(\"PUBLISHER_DB_PASSWORD\" in os.environ)'",
        f'{IN} python -c \'import os; os.environ.setdefault("TZ", "UTC"); print(os.getenv("TZ"))\'',
        f'{IN} python - <<\'E\'\nimport os\nos.environ["PYSPARK_SUBMIT_ARGS"] = "--x"\nE',
        "docker compose --profile dev run --rm dev python3 -c 'import os; print(dict(os.environ))'",
        "docker compose --profile dev run --rm dev grep -rn 'dict(os.environ)' src",
        "grep -rn 'os.environ' src",
        "python - <<'E'\nimport os\nprint(len(os.environ))\nE",
        f"{IN} bash -c 'export TZ=UTC; date'",
        "cat > job.py <<'E'\nimport os\nprint(dict(os.environ))\nE",
        "docker compose logs capture | grep -i environ",
        f"{IN} python -c 'from os import environ; print(environ[\"TZ\"])'",
        f"{IN} grep -rn environ /app/src",
        f"{IN} bash -c 'declare -x TZ=UTC; date'",
        f"{IN} python -c 'import os, subprocess; subprocess.run([\"date\"], env=os.environ)'",
    ],
)
def test_a_program_that_reads_one_setting_is_allowed(command):
    assert exit_code("Bash", command=command) == 0
