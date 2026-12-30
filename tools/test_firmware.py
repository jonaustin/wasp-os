# SPDX-License-Identifier: LGPL-3.0-or-later
"""Tests for tools/firmware.sh and tools/firmware-build.sh.

Nothing here builds firmware or talks to a watch: docker and wasptool are
stand-ins on PATH, and the build's report is what they print.
"""
import os
import pty
import shlex
import shutil
import subprocess
import tomllib
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
REPO = TOOLS.parent

# Six faces, as wasp.toml has them: their line does not fit in 80 columns.
SIX_FACES = ('clock,week_clock (default),chrono,pixel_clock,'
             'word_clock,fibonacci_clock')

DOCKER_STUB = r'''#!/bin/sh
# Stands in for docker: it answers "info", records "build", and for "run"
# writes what tools/firmware-build.sh would report, without building.
mode=${FAKE_DOCKER_MODE:-ok}
calls=${FAKE_DOCKER_CALLS:-/dev/null}

case $1 in
info)
    [ "$mode" = nodocker ] && exit 1
    exit 0
    ;;
image)
    # The script asks "docker image inspect IMAGE". Missing by default;
    # tests can request an existing image with FAKE_DOCKER_IMAGE=existing.
    echo "image $*" >>"$calls"
    [ "${FAKE_DOCKER_IMAGE:-missing}" = existing ] && exit 0
    exit 1
    ;;
build)
    echo "build $*" >>"$calls"
    exit 0
    ;;
run)
    echo "run $*" >>"$calls"
    out=
    version=unknown
    while [ $# -gt 0 ]; do
        arg=$1
        shift
        case $arg in
        -e)
            value=${1-}
            shift
            case $value in VERSION=*) version=${value#VERSION=} ;;
            esac
            ;;
        -v)
            mount=${1-}
            shift
            case $mount in *:/out) out=${mount%:/out} ;;
            esac
            ;;
        esac
    done
    printf 'fake build log\n' >"$out/build.log"
    package=wasp-os-pinetime-$version.zip
    case $mode in
    toobig)
        printf "region \`FLASH_TEXT' overflowed by 26674 bytes\n" \
            >>"$out/build.log"
        exit 1
        ;;
    buildfail)
        echo 'arm-none-eabi-gcc: error: syntax error' >>"$out/build.log"
        exit 1
        ;;
    badtoml)
        echo 'ERROR=wasp.toml names a missing file: apps/nope.py'
        exit 1
        ;;
    esac
    : >"$out/$package"
    echo "APPS=${FAKE_APPS:-heart,calculator,game_of_life,faces}"
    echo "FACES=${FAKE_FACES:-clock,week_clock (default),chrono,terminal}"
    echo "PACKAGE=$package"
    echo "FREE_FLASH=${FAKE_FREE_FLASH:-13107}"
    exit 0
    ;;
esac
exit 0
'''

# What the real "app switch" prints when it moves the uploads, so a test can
# check the script passes it through in place.
SWITCH_BLOCK = (
    'Installed. These uploads are now built in:\n'
    '  terminal       in use as your watch face\n'
    'Watch face   terminal (built in)\n'
    'Deleted      terminal\n'
    'RAM free     18 KB\n'
)

WASPTOOL_STUB = '''#!/bin/sh
# Stands in for wasptool: it records what it is asked to do and answers the
# switch step. FAKE_WASPTOOL_APP=0 is a wasptool without the "app"
# commands, as the one published on PyPI is.
args="$*"
case " $args " in
*" --help "*)
    # A probe, not something the script does on the watch
    [ "${FAKE_WASPTOOL_APP:-1}" = 1 ] || exit 2
    exit 0
    ;;
esac
printf '%s\\n' "$args" >>"${FAKE_WASPTOOL_CALLS:?}"
if [ "$1" = app ]; then
    printf '%b' "$FAKE_SWITCH_BLOCK"
    exit "${FAKE_WASPTOOL_SWITCH_STATUS:-0}"
fi
exit ${FAKE_WASPTOOL_STATUS:-0}
'''

UV_STUB = '''#!/bin/sh
printf '%s\\n' "$*" >>"${FAKE_UV_CALLS:?}"
printf '%b' "$FAKE_SWITCH_BLOCK"
exit ${FAKE_UV_STATUS:-0}
'''


class Rig:
    """A scratch checkout with stand-ins for docker and wasptool.

    uv is on the PATH only when with_uv is set: the script uses it to run
    the wasptool in the checkout when the one on the PATH has no "app"
    commands.
    """

    def __init__(self, tmp_path, mode='ok', env=None, root_name='checkout',
                 with_uv=False):
        self.root = tmp_path / root_name
        (self.root / 'tools').mkdir(parents=True)
        shutil.copy(TOOLS / 'firmware.sh', self.root / 'tools' / 'firmware.sh')
        shutil.copy(TOOLS / 'firmware.Dockerfile',
                    self.root / 'tools' / 'firmware.Dockerfile')
        (self.root / 'build-pinetime').mkdir()
        git = ['git', '-c', 'user.email=t@example.com', '-c', 'user.name=test']
        subprocess.run(['git', 'init', '-q'], cwd=self.root, check=True)
        subprocess.run(git + ['commit', '-q', '--allow-empty', '-m', 'init'],
                       cwd=self.root, check=True)
        self.version = subprocess.run(
            ['git', 'describe', '--tags', '--always', '--dirty'],
            cwd=self.root, capture_output=True, text=True,
            check=True).stdout.strip().removeprefix('v')
        self.package = f'wasp-os-pinetime-{self.version}.zip'

        # Nowhere near the checkout: the script must work from anywhere.
        self.elsewhere = tmp_path / 'elsewhere'
        self.elsewhere.mkdir()

        self.bin = tmp_path / 'bin'
        self.bin.mkdir()
        for name, body in (('docker', DOCKER_STUB),
                           ('wasptool', WASPTOOL_STUB)):
            stub = self.bin / name
            stub.write_text(body)
            stub.chmod(0o755)
        path = f'{self.bin}:'
        if with_uv:
            uvbin = tmp_path / 'uv-bin'
            uvbin.mkdir()
            stub = uvbin / 'uv'
            stub.write_text(UV_STUB)
            stub.chmod(0o755)
            path += f'{uvbin}:'
        # Nothing else from the environment: a real uv or wasptool on the
        # machine running the tests must not be what these run
        path += '/usr/bin:/bin'

        self.docker_calls = tmp_path / 'docker-calls'
        self.wasptool_calls = tmp_path / 'wasptool-calls'
        self.uv_calls = tmp_path / 'uv-calls'
        self.env = {
            'PATH': path,
            'FAKE_DOCKER_MODE': mode,
            'FAKE_DOCKER_CALLS': str(self.docker_calls),
            'FAKE_WASPTOOL_CALLS': str(self.wasptool_calls),
            'FAKE_UV_CALLS': str(self.uv_calls),
            'FAKE_DOCKER_IMAGE': 'existing',
            'FAKE_SWITCH_BLOCK': SWITCH_BLOCK,
        }
        self.env.update(env or {})

    def run(self, *args, stdin='', cwd=None):
        return subprocess.run(
            ['bash', str(self.root / 'tools' / 'firmware.sh'), *args],
            cwd=cwd or self.elsewhere, env=self.env, input=stdin,
            capture_output=True, text=True)

    def run_in_terminal(self, *args, answer):
        """Run with a real terminal on stdin, answering one line."""
        master, slave = pty.openpty()
        try:
            process = subprocess.Popen(
                ['bash', str(self.root / 'tools' / 'firmware.sh'), *args],
                cwd=self.elsewhere, env=self.env, stdin=slave,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        finally:
            os.close(slave)
        os.write(master, answer.encode())
        stdout, stderr = process.communicate(timeout=30)
        os.close(master)
        return subprocess.CompletedProcess(
            process.args, process.returncode, stdout, stderr)

    @property
    def installed(self):
        if not self.wasptool_calls.exists():
            return []
        return self.wasptool_calls.read_text().splitlines()

    @property
    def uv(self):
        if not self.uv_calls.exists():
            return []
        return self.uv_calls.read_text().splitlines()

    @property
    def docker_builds(self):
        if not self.docker_calls.exists():
            return 0
        return sum(1 for line in self.docker_calls.read_text().splitlines()
                   if line.startswith('build '))

    @property
    def docker_built(self):
        return self.docker_builds > 0

    @property
    def docker_runs(self):
        if not self.docker_calls.exists():
            return 0
        return sum(1 for line in self.docker_calls.read_text().splitlines()
                   if line.startswith('run '))


def expected_summary(rig):
    return (
        'Built in\n'
        '  Apps    heart, calculator, game_of_life, faces\n'
        '  Faces   clock, week_clock (default), chrono, terminal\n'
        'Flash     12.8 KB free\n'
        f'Package   build-pinetime/{rig.package}\n'
    )


def test_build_only_shows_summary_and_installs_nothing(tmp_path):
    rig = Rig(tmp_path)
    result = rig.run('--build-only')
    assert result.returncode == 0, result.stderr
    assert result.stdout == expected_summary(rig)
    assert rig.installed == []


def test_missing_image_is_built_once(tmp_path):
    rig = Rig(tmp_path, env={'FAKE_DOCKER_IMAGE': 'missing'})
    result = rig.run('--build-only')
    assert result.returncode == 0, result.stderr
    assert rig.docker_builds == 1
    assert result.stdout.startswith('Creating the build image, once (')
    assert result.stdout.endswith(expected_summary(rig))


def test_existing_image_is_reused(tmp_path):
    rig = Rig(tmp_path)
    result = rig.run('--build-only')
    assert result.returncode == 0, result.stderr
    assert rig.docker_builds == 0
    assert 'Creating the build image' not in result.stdout


def test_answering_yes_installs(tmp_path):
    rig = Rig(tmp_path)
    result = rig.run_in_terminal(answer='y\n')
    assert result.returncode == 0, result.stderr
    assert result.stdout == (
        expected_summary(rig)
        + '\nInstall on the watch? [y/N] \n'
        + f'Installed build-pinetime/{rig.package}\n'
        + SWITCH_BLOCK
    )
    assert result.stderr == ''
    assert rig.installed == [
        f'ota {rig.root / "build-pinetime" / rig.package}',
        'app switch',
    ]


def test_answering_no_installs_nothing(tmp_path):
    rig = Rig(tmp_path)
    result = rig.run_in_terminal(answer='n\n')
    assert result.returncode == 0, result.stderr
    assert result.stdout == (
        expected_summary(rig)
        + '\nInstall on the watch? [y/N] \n'
        + 'Nothing installed.\n'
    )
    assert result.stderr == ''
    assert rig.installed == []


def test_no_terminal_installs_nothing(tmp_path):
    rig = Rig(tmp_path)
    result = rig.run(stdin='')
    assert result.returncode == 0, result.stderr
    assert 'Nothing installed.' in result.stdout
    assert rig.installed == []


def test_piped_answer_does_not_install(tmp_path):
    rig = Rig(tmp_path)
    result = rig.run(stdin='y\n')
    assert result.returncode == 0, result.stderr
    assert result.stdout == expected_summary(rig) + 'Nothing installed.\n'
    assert rig.installed == []


def test_yes_installs_without_asking(tmp_path):
    rig = Rig(tmp_path)
    result = rig.run('--yes')
    assert result.returncode == 0, result.stderr
    assert 'Install on the watch?' not in result.stdout
    assert rig.installed == [
        f'ota {rig.root / "build-pinetime" / rig.package}',
        'app switch --yes',
    ]
    assert result.stdout.endswith(SWITCH_BLOCK)


def test_build_only_never_contacts_the_watch(tmp_path):
    rig = Rig(tmp_path)
    result = rig.run('--build-only')
    assert result.returncode == 0, result.stderr
    assert rig.installed == []
    assert 'now built in' not in result.stdout


def test_a_switch_that_fails_says_the_step_was_not_done(tmp_path):
    rig = Rig(tmp_path, env={'FAKE_WASPTOOL_SWITCH_STATUS': '1'})
    result = rig.run('--yes')
    # The install worked, so the run is not a failure
    assert result.returncode == 0, result.stderr
    assert f'Installed build-pinetime/{rig.package}' in result.stdout
    assert 'The firmware is installed, but this step was not done.' \
        in result.stderr
    assert '  wasptool app switch --yes' in result.stderr
    # It does not build or install again
    assert rig.docker_runs == 1
    assert rig.installed[-1] == 'app switch --yes'


def test_the_switch_uses_the_checkout_when_the_path_has_no_app(tmp_path):
    rig = Rig(tmp_path, with_uv=True,
              env={'FAKE_WASPTOOL_APP': '0', 'FAKE_UV_STATUS': '1'})
    result = rig.run('--yes')
    assert result.returncode == 0, result.stderr
    assert rig.installed == [
        f'ota {rig.root / "build-pinetime" / rig.package}']
    (uv_call,) = rig.uv
    assert uv_call == (
        f'run --frozen --project {rig.root / "tools" / "wasptool"} '
        'wasptool app switch --yes')
    # The retry command is the one that works here, not the one on the PATH
    retry = next(line for line in result.stderr.splitlines()
                 if 'wasptool app switch' in line)
    assert shlex.split(retry.strip()) == [
        f'UV_PROJECT_ENVIRONMENT={rig.root / "build-pinetime" / "wasptool"}',
        'uv', 'run', '--frozen', '--project',
        str(rig.root / 'tools' / 'wasptool'), 'wasptool', 'app', 'switch',
        '--yes']


def test_no_wasptool_with_the_app_commands_says_how_to_get_one(tmp_path):
    rig = Rig(tmp_path, env={'FAKE_WASPTOOL_APP': '0'})
    result = rig.run('--yes')
    assert result.returncode == 0, result.stderr
    assert f'Installed build-pinetime/{rig.package}' in result.stdout
    retry = next(line for line in result.stderr.splitlines()
                 if line.startswith('  uv tool install'))
    assert shlex.split(retry.strip()) == [
        'uv', 'tool', 'install', str(rig.root / 'tools' / 'wasptool')]
    assert rig.uv == []


def test_installs_the_package_from_another_directory(tmp_path):
    rig = Rig(tmp_path)
    result = rig.run('--yes', cwd=rig.elsewhere)
    assert result.returncode == 0, result.stderr
    (package,) = [line for line in rig.installed if line.startswith('ota ')]
    assert package.startswith('ota /')
    assert Path(package[4:]) == rig.root / 'build-pinetime' / rig.package
    assert Path(package[4:]).exists()
    assert 'Installed build-pinetime/' in result.stdout


def test_a_failed_install_prints_the_command_to_try_again(tmp_path):
    rig = Rig(tmp_path, env={'FAKE_WASPTOOL_STATUS': '1'})
    result = rig.run('--yes')
    packagepath = rig.root / 'build-pinetime' / rig.package
    assert result.returncode != 0
    assert 'The install failed. The watch may be waiting in its bootloader.' \
        in result.stderr
    assert f'  wasptool ota {packagepath}' in result.stderr
    assert 'Installed' not in result.stdout
    # It does not rebuild: the package is still the one to send again.
    assert rig.docker_runs == 1
    assert rig.installed == [f'ota {packagepath}']


def test_retry_command_quotes_a_path_with_spaces(tmp_path):
    rig = Rig(tmp_path, root_name='checkout with space',
              env={'FAKE_WASPTOOL_STATUS': '1'})
    result = rig.run('--yes')
    packagepath = rig.root / 'build-pinetime' / rig.package
    retry = next(line for line in result.stderr.splitlines()
                 if line.startswith('  wasptool ota '))
    assert shlex.split(retry.strip()) == [
        'wasptool', 'ota', str(packagepath)]


def test_too_big_says_by_how_much(tmp_path):
    rig = Rig(tmp_path, mode='toobig')
    result = rig.run('--build-only')
    assert result.returncode != 0
    assert 'Too big by 26.1 KB: remove some apps or faces from wasp.toml.' \
        in result.stderr
    assert 'Nothing was installed. Log: build-pinetime/build.log' \
        in result.stderr
    assert rig.installed == []


def test_build_failure_names_the_log(tmp_path):
    rig = Rig(tmp_path, mode='buildfail')
    result = rig.run('--build-only')
    assert result.returncode != 0
    assert 'The build failed. Log: build-pinetime/build.log' in result.stderr
    assert rig.installed == []


def test_docker_not_running_stops_before_building(tmp_path):
    rig = Rig(tmp_path, mode='nodocker')
    result = rig.run('--build-only')
    assert result.returncode != 0
    assert 'Docker is not running.' in result.stderr
    assert not rig.docker_built
    assert rig.installed == []


def test_a_wasp_toml_problem_is_relayed(tmp_path):
    rig = Rig(tmp_path, mode='badtoml')
    result = rig.run('--build-only')
    assert result.returncode != 0
    assert 'wasp.toml names a missing file: apps/nope.py' in result.stderr
    assert rig.installed == []


def test_summary_fits_80_columns(tmp_path):
    rig = Rig(tmp_path, env={'FAKE_FACES': SIX_FACES})
    result = rig.run('--build-only')
    assert result.returncode == 0, result.stderr
    lines = result.stdout.splitlines()
    assert all(len(line) <= 80 for line in lines), lines
    # Six faces do not fit on one line: they wrap, indented under it.
    assert lines[2].startswith('  Faces   ')
    assert lines[2].endswith(',')
    assert lines[3] == '          fibonacci_clock'
    assert lines[4].startswith('Flash     ')
    shown = ' '.join(lines[2:4])
    for face in SIX_FACES.split(','):
        assert face in shown


def validate(config, tmp_path, src=None):
    """Run the container script's validation on a wasp.toml of its own."""
    source = src or tmp_path / 'src'
    if src is None:
        source.mkdir(exist_ok=True)
        (source / 'wasp.toml').write_text(config)
    return subprocess.run(
        ['bash', str(TOOLS / 'firmware-build.sh'), '--validate-only'],
        cwd=tmp_path, env={'SRC': str(source), 'PATH': os.environ['PATH']},
        capture_output=True, text=True)


def test_validate_reports_a_missing_file(tmp_path):
    result = validate("[[app]]\nfile = 'apps/nope.py'\n"
                      "[[watchface]]\nfile = 'watch_faces/clock.py'\n",
                      tmp_path)
    assert result.returncode != 0
    assert 'wasp.toml names a missing file: apps/nope.py' in result.stdout


def test_validate_reports_malformed_toml(tmp_path):
    result = validate('[[app]\nfile = \n', tmp_path)
    assert result.returncode != 0
    assert 'wasp.toml is not valid TOML' in result.stdout


def test_validate_needs_both_an_app_and_a_face(tmp_path):
    result = validate("[[app]]\nfile = 'apps/heart.py'\n", tmp_path)
    assert result.returncode != 0
    assert '[[watchface]]' in result.stdout


def test_validate_lists_the_real_wasp_toml(tmp_path):
    # What wasp.toml selects, worked out here rather than written down, so
    # editing wasp.toml does not break the test.
    config = tomllib.loads((REPO / 'wasp.toml').read_text())

    def name(entry):
        return Path(entry['file']).stem

    default = config['watchface'][0]
    for face in config['watchface']:
        if face.get('default'):
            default = face
    result = validate('', tmp_path, src=REPO)
    assert result.returncode == 0, result.stdout + result.stderr
    lines = dict(line.split('=', 1) for line in result.stdout.splitlines())
    assert lines['APPS'] == ','.join(name(entry) for entry in config['app'])
    assert lines['FACES'] == ','.join(
        name(entry) + (' (default)' if entry is default else '')
        for entry in config['watchface'])
