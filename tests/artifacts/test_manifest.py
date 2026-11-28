import pytest

from core.artifacts import manifest as M

SKILL = "---\nname: demo\ndescription: does a thing\ntriggers: [a, b]\nallow: [praw, 'head:ENG']\n---\nBody text.\n"
SCHEMA = '[input_schema]\ntype = "object"\nadditionalProperties = false\n[input_schema.properties.q]\ntype = "string"\n'
TOOL = 'name = "demo"\ndescription = "d"\nlanguage = "python"\nclass = "read"\nhosts = ["api.example.com"]\n' \
       'secrets = ["ART_DEMO_TOKEN"]\n'


def put(tmp, name, text):
    (tmp / name).write_text(text)
    return tmp


def tok(tmp, type_):
    with pytest.raises(M.ManifestError) as e:
        M.load(tmp, type_)
    return e.value.token


def test_skill_ok(tmp_path):
    m = M.load(put(tmp_path, "SKILL.md", SKILL), "skill")
    assert m["name"] == "demo" and m["triggers"] == ["a", "b"] and m["allow"] == ["praw", "head:ENG"]


@pytest.mark.parametrize("text,token", [
    (SKILL.replace("name: demo\n", "name: demo\nextra: 1\n"), "manifest_invalid:extra"),
    (SKILL.replace("description: does a thing\n", ""), "manifest_invalid:description"),
    (SKILL.replace("Body text.", " "), "manifest_invalid:body"),
    ("no frontmatter", "manifest_invalid:frontmatter"),
    (SKILL.replace("name: demo", "name: &a demo"), "manifest_invalid:frontmatter"),
    (SKILL.replace("triggers: [a, b]", "triggers: [x, *a]"), "manifest_invalid:frontmatter"),
    (SKILL.replace("Body text.", "Bo‮dy"), "skill_unreviewable"),
    (SKILL.replace("allow: [praw", "allow: [root"), "manifest_invalid:allow"),
    (SKILL.replace("[a, b]", "[" + ",".join("t%d" % i for i in range(11)) + "]"), "manifest_invalid:triggers"),
])
def test_skill_bad(tmp_path, text, token):
    assert tok(put(tmp_path, "SKILL.md", text), "skill") == token


def test_tool_ok_defaults(tmp_path):
    m = M.load(put(tmp_path, "manifest.toml", TOOL + SCHEMA), "tool")
    assert m["timeout_s"] == 30 and m["class"] == "read" and m["allow"] is None


@pytest.mark.parametrize("text,token", [
    (TOOL.replace('"read"', '"settings"') + SCHEMA, "class_forbidden"),
    (TOOL.replace('"read"', '"payment"') + SCHEMA, "class_forbidden"),
    (TOOL.replace('"read"', '"blocked"') + SCHEMA, "class_forbidden"),
    (TOOL.replace('"read"', '"nuke"') + SCHEMA, "class_forbidden"),
    (TOOL.replace("python", "node") + SCHEMA, "language_invalid"),
    ("bogus = 1\n" + TOOL + SCHEMA, "manifest_invalid:bogus"),
    (TOOL.replace("api.example.com", "*.example.com") + SCHEMA, "host_invalid"),
    (TOOL.replace("api.example.com", "10.0.0.1") + SCHEMA, "host_invalid"),
    (TOOL.replace("api.example.com", "a.com:443") + SCHEMA, "host_invalid"),
    (TOOL.replace("api.example.com", "x.local") + SCHEMA, "host_invalid"),
    (TOOL.replace('["api.example.com"]', str(["h%d.example.com" % i for i in range(11)])) + SCHEMA, "too_many_hosts"),
    (TOOL.replace("ART_DEMO_TOKEN", "MCP_GITHUB_TOKEN") + SCHEMA, "secret_name_invalid"),
    (TOOL.replace("ART_DEMO_TOKEN", "ART_OTHER_TOKEN") + SCHEMA, "secret_name_invalid"),
    (TOOL.replace('["ART_DEMO_TOKEN"]', str(["ART_DEMO_K%d" % i for i in range(6)])) + SCHEMA, "secret_name_invalid"),
    (TOOL, "manifest_invalid:input_schema"),
    (TOOL + '[input_schema]\ntype = "object"\n', "schema_invalid"),  # no additionalProperties:false
    (TOOL + '[input_schema]\ntype = "array"\nadditionalProperties = false\n', "schema_invalid"),
    (TOOL + '[input_schema]\ntype = "object"\nadditionalProperties = false\nrequired = 5\n', "schema_invalid"),
    (TOOL + '[input_schema]\ntype = "object"\nadditionalProperties = false\ndescription = "' + "x" * 201 + '"\n', "schema_invalid"),
    (TOOL + '[input_schema]\ntype = "object"\nadditionalProperties = false\ndescription = "a\\u202eb"\n', "skill_unreviewable"),
    (TOOL.replace('description = "d"', 'description = "' + "x" * 301 + '"') + SCHEMA, "manifest_invalid:description"),
    (TOOL.replace('description = "d"', 'description = "a\\u202eb"') + SCHEMA, "skill_unreviewable"),
    (TOOL + "timeout_s = 500\n" + SCHEMA, "manifest_invalid:timeout_s"),
    ("name = ", "manifest_invalid:manifest.toml"),
])
def test_tool_bad(tmp_path, text, token):
    assert tok(put(tmp_path, "manifest.toml", text), "tool") == token


def mcp_dir(tmp, server, policy='[tools.ping]\nclass = "read"\n', entry=True):
    put(tmp, "server.toml", server)
    put(tmp, "policy.toml", policy)
    if entry:
        put(tmp, "server.py", "")
    return tmp


MCP = 'name = "demo"\ndescription = "d"\nlanguage = "node"\nentry = "server.py"\n'


def test_mcp_ok(tmp_path):
    m = M.load(mcp_dir(tmp_path, MCP), "mcp")
    assert m["call_timeout_s"] == 60 and m["policy"] == {"ping": "read"}


@pytest.mark.parametrize("server,policy,entry,token", [
    (MCP + 'command = "x"\n', None, True, "manifest_invalid:command"),
    (MCP + 'env = {}\n', None, True, "manifest_invalid:env"),
    (MCP.replace("node", "ruby"), None, True, "language_invalid"),
    (MCP.replace("server.py", "../x"), None, True, "manifest_invalid:entry"),
    (MCP.replace("server.py", "/etc/passwd"), None, True, "manifest_invalid:entry"),
    (MCP, None, False, "manifest_invalid:entry"),
    (MCP + "call_timeout_s = 2\n", None, True, "manifest_invalid:call_timeout_s"),
    (MCP, '[tools.ping]\nclass = "settings"\n', True, "class_forbidden"),
    (MCP, '[tools.ping]\nclass = "read"\nextra = 1\n', True, "manifest_invalid:policy.tools"),
    (MCP, "", True, "manifest_invalid:policy.tools"),
    (MCP, '[tools."bad name"]\nclass = "read"\n', True, "manifest_invalid:policy.tools"),
    (MCP, '[sandbox]\nx = 1\n', True, "manifest_invalid:sandbox"),
])
def test_mcp_bad(tmp_path, server, policy, entry, token):
    mcp_dir(tmp_path, server, '[tools.ping]\nclass = "read"\n' if policy is None else policy, entry)
    assert tok(tmp_path, "mcp") == token


PLUGIN = 'name = "demo"\ndescription = "d"\n[[parts]]\ntype = "skill"\nname = "one"\npath = "parts/one"\n'


def test_plugin_ok(tmp_path):
    assert M.load(put(tmp_path, "plugin.toml", PLUGIN), "plugin")["parts"][0]["name"] == "one"


@pytest.mark.parametrize("text,token", [
    (PLUGIN.replace("skill", "plugin"), "manifest_invalid:parts"),
    (PLUGIN.replace("parts/one", "../one"), "manifest_invalid:parts"),
    (PLUGIN + '[[parts]]\ntype = "skill"\nname = "one"\npath = "parts/one"\n', "manifest_invalid:parts"),
    (PLUGIN.split("[[parts]]")[0], "manifest_invalid:parts"),
    (PLUGIN + "".join(f'[[parts]]\ntype = "skill"\nname = "p{i}"\npath = "parts/p{i}"\n' for i in range(10)), "too_large:parts"),
    (PLUGIN + "x = 1\n", "manifest_invalid:x"),
])
def test_plugin_bad(tmp_path, text, token):
    assert tok(put(tmp_path, "plugin.toml", text), "plugin") == token
