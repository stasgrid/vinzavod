"""Recovery's public CLI: authenticated encryption, verification, bounded safe extraction."""
import json
import os
from pathlib import Path
import subprocess
import sys

ROOT=Path(__file__).resolve().parents[1]


def test_encrypted_package_roundtrip_integrity_and_wrong_key(tmp_path):
    key=tmp_path/'identity.agekey'
    subprocess.run([str(Path.home()/'.local/bin/age-keygen'),'-o',str(key)],check=True,capture_output=True)
    public=subprocess.check_output([str(Path.home()/'.local/bin/age-keygen'),'-y',str(key)],text=True).strip()
    source=tmp_path/'source';source.mkdir();(source/'private-config.json').write_text('{"example":"test-only-private-value"}')
    archive=tmp_path/'backup.age';target=tmp_path/'restore'
    command=[sys.executable,'-m','deploy.recovery']
    result=subprocess.run(command+['encrypt','--source',str(source),'--recipient',public,'--output',str(archive)],cwd=ROOT,capture_output=True,text=True)
    assert result.returncode==0,result.stderr
    assert b'test-only-private-value' not in archive.read_bytes()
    assert archive.stat().st_mode & 0o777==0o600
    result=subprocess.run(command+['verify','--archive',str(archive),'--identity',str(key),'--output',str(target)],cwd=ROOT,capture_output=True,text=True)
    assert result.returncode==0,result.stderr
    assert (target/'payload/private-config.json').read_text()==(source/'private-config.json').read_text()
    assert json.loads((target/'manifest.json').read_text())['files']['private-config.json']['size']==len((source/'private-config.json').read_bytes())
    damaged=tmp_path/'damaged.age';data=bytearray(archive.read_bytes());data[-5]^=1;damaged.write_bytes(data)
    result=subprocess.run(command+['verify','--archive',str(damaged),'--identity',str(key),'--output',str(tmp_path/'invalid')],cwd=ROOT,capture_output=True,text=True)
    assert result.returncode!=0 and not (tmp_path/'invalid').exists()
    assert 'test-only-private-value' not in result.stdout+result.stderr
    other=tmp_path/'wrong.agekey';subprocess.run([str(Path.home()/'.local/bin/age-keygen'),'-o',str(other)],check=True,capture_output=True)
    result=subprocess.run(command+['verify','--archive',str(archive),'--identity',str(other),'--output',str(tmp_path/'wrong')],cwd=ROOT,capture_output=True,text=True)
    assert result.returncode!=0 and not (tmp_path/'wrong').exists()


def test_package_refuses_symlink_escape(tmp_path):
    source=tmp_path/'source';source.mkdir();(source/'escape').symlink_to('/etc/passwd')
    key=tmp_path/'identity.agekey'
    subprocess.run([str(Path.home()/'.local/bin/age-keygen'),'-o',str(key)],check=True,capture_output=True)
    recipient=subprocess.check_output([str(Path.home()/'.local/bin/age-keygen'),'-y',str(key)],text=True).strip()
    result=subprocess.run([sys.executable,'-m','deploy.recovery','encrypt','--source',str(source),'--recipient',recipient,'--output',str(tmp_path/'unsafe.age')],cwd=ROOT,capture_output=True,text=True)
    assert result.returncode!=0 and not (tmp_path/'unsafe.age').exists()
