from factory.repository import record_changes, read_diff

def test_records_generated_changes_on_agent_branch(tmp_path):
    (tmp_path/'app.py').write_text('print("hello")\n')
    repo=record_changes(tmp_path,'abcdef123456')
    assert repo['branch']=='agent/abcdef123456'
    assert len(repo['commit'])==40
    assert '+print("hello")' in read_diff(tmp_path)
