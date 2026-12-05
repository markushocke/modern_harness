from modern_harness.indexer import chunks, documents

def test_chunks():
    fragments=list(chunks("sample", "\n".join(str(i) for i in range(121))))
    assert [f.line for f in fragments]==[1,61,121]

def test_hidden_files(tmp_path):
    (tmp_path/"a.md").write_text("hello")
    (tmp_path/".secret.md").write_text("secret")
    assert len(list(documents(tmp_path)))==1

def test_agent_config_and_credentials_excluded(tmp_path):
    (tmp_path / "opencode.json").write_text('{"apiKey":"secret"}')
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / "token.json").write_text('{"token":"secret"}')
    (tmp_path / "ok.md").write_text("approved")
    assert [source for source, _, _ in documents(tmp_path)] == [str(tmp_path / "ok.md")]
