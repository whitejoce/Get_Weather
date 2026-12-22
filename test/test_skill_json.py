"""skill 脚本 --json/--raw 数据模式离线测试(今日 AI 解读的数据契约)。"""

import importlib.util
from datetime import datetime
import json
from pathlib import Path

import pytest

SKILL_SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "skills"
    / "querying-weather"
    / "scripts"
    / "GetWeather.py"
)
FIXTURES = Path(__file__).resolve().parent / "sample"


@pytest.fixture(scope="module")
def skill():
    spec = importlib.util.spec_from_file_location("skill_getweather", SKILL_SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_skill_script_is_standalone():
    source = SKILL_SCRIPT.read_text(encoding="utf-8")
    assert "from get_weather" not in source
    assert "import get_weather" not in source
    assert "sys.path" not in source


@pytest.fixture
def serve_fixtures(skill, monkeypatch):
    idx = (FIXTURES / "weather_index_jiaxing.html").read_text(encoding="utf-8")
    cal = (FIXTURES / "calendar_new_jiaxing.html").read_text(encoding="utf-8")

    def fake_fetch_text(url, headers=None, *, timeout=10):
        if "weather_index" in url:
            return idx
        if "calendar_new" in url:
            return cal
        raise AssertionError(f"不应请求: {url}")

    monkeypatch.setattr(skill, "fetch_text", fake_fetch_text)
    return skill


def test_get_weather_data_clean_structure(serve_fixtures):
    data = serve_fixtures.get_weather_data("101210301", today="20260929")
    clean = data["clean"]

    assert clean["数据源"] == "中国天气网(网页抓取)"
    assert clean["城市"] == {"名称": "嘉兴", "英文": "jiaxing", "代码": "101210301"}
    assert clean["实况"]["天气"] == "阴"
    assert clean["实况"]["空气质量"] == {"AQI": "26", "等级": "优", "PM2.5": "26"}
    assert clean["今日"] == {"白天": "小雨", "夜晚": "多云", "最高温": "26", "最低温": "22"}
    assert clean["昨日"]["日期"] == "20260928"
    assert clean["昨日"]["最高温"] == "26"
    assert clean["昨日"]["最低温"] == "22"
    assert clean["解读"] == "今天白天有小雨，夜晚多云，温度和昨天差不多，现在24°，空气不错。"
    assert len(clean["生活指数"]) == 30
    assert "雨伞指数" in clean["生活指数"]
    assert len(clean["五日预报"]) == 5
    assert clean["五日预报"][0]["说明"] == "今天"
    assert clean["五日预报"][0]["白天"] == "小雨"
    assert clean["预警"] == []


def test_get_weather_data_raw_structure(serve_fixtures):
    data = serve_fixtures.get_weather_data("101210301", today="20260929")
    raw = data["raw"]

    assert raw["dataSK"]["cityname"] == "嘉兴"
    assert raw["alarmDZ"] == {"w": []}
    assert len(raw["fc"]) == 5
    assert raw["fc40"] and raw["yesterday_obs"]["date"] == "20260928"


def test_clean_data_is_json_serializable(serve_fixtures):
    data = serve_fixtures.get_weather_data("101210301", today="20260929")

    for part in ("clean", "raw"):
        payload = json.dumps(data[part], ensure_ascii=False)
        assert json.loads(payload) == data[part]


def test_json_assignment_respects_strings_and_variable_boundaries(skill):
    source = 'var old_alarmDZ={"w":[]}; var alarmDZ={"w":[{"w9":"大风 } [ 请注意"}]};'
    assert skill.read_json_assignment(source, "alarmDZ", dict) == (
        {"w": [{"w9": "大风 } [ 请注意"}]}, "ok"
    )
    assert skill.read_json_assignment("var alarmDZ = null;", "alarmDZ", dict) == (None, "invalid")
    assert skill.read_json_assignment("var alarmDZ = ; var dataSK = {};", "alarmDZ", dict) == (None, "invalid")
    assert skill.read_json_assignment("var old_alarmDZ = {};", "alarmDZ", dict) == (None, "missing")
    assert skill.extract_fc40('var fc40 = [{"note":"]"}];') == [{"note": "]"}]


@pytest.mark.parametrize("alarm, alarm_status", [
    ('var alarmDZ={"w":[]};', "ok"),
    ('var alarmDZ={"w":null};', "invalid"),
    ("", "missing"),
])
def test_cli_includes_fetch_page_once_and_skip_key(skill, monkeypatch, capsys, alarm, alarm_status):
    page = (FIXTURES / "weather1dn_shanghai.html").read_text(encoding="utf-8")
    urls = []
    now = datetime.fromisoformat("2026-12-22T14:05:00+08:00")
    fetch_includes = skill.fetch_weather_includes

    def fake_fetch(url, headers=None):
        urls.append(url.split("?")[0])
        if "weather_index" in url:
            return ('var dataSK={"city":"101020100","cityname":"上海","temp":"0","weather":"阴"};'
                    'var fc={"f":null};' + alarm)
        if "calendar_new" in url:
            return "var fc40=[];"
        assert url == "https://www.weather.com.cn/weather1dn/101020100.shtml"
        return page

    def unexpected(*args, **kwargs):
        pytest.fail("扩展模式不得读取或使用 API Key")

    monkeypatch.setattr(skill, "fetch_text", fake_fetch)
    monkeypatch.setattr(skill, "fetch_weather_includes", lambda code, includes: fetch_includes(code, includes, now=now))
    monkeypatch.setattr(skill, "_load_api_key", unexpected)
    monkeypatch.setattr(skill, "get_weather_data_api", unexpected)
    monkeypatch.setattr("sys.argv", ["GetWeather.py", "--city-code", "101020100", "--json",
                                     "--include", "hourly,observations"])
    skill.main()
    assert len(urls) == 3
    assert urls.count("https://www.weather.com.cn/weather1dn/101020100.shtml") == 1
    result = json.loads(capsys.readouterr().out)
    assert result["预警"] == []
    assert result["数据状态"] == {"预警": alarm_status, "五日预报": "invalid", "生活指数": "missing"}
    forecast = result["逐小时预报"]
    assert forecast["状态"] == "ok"
    assert [row["时间"] for row in forecast["记录"]] == [
        "2026-12-22T15:00:00+08:00", "2026-12-22T16:00:00+08:00", "2026-12-22T17:00:00+08:00",
    ]
    assert forecast["记录"][0]["风向"] == "东南风"
    observations = result["逐小时实况"]["记录"]
    assert observations[0]["时间"] == "2026-12-21T16:00:00+08:00"
    assert observations[0]["降水量(mm)"] == 0.1
    assert observations[1]["时间"] == "2026-12-21T23:00:00+08:00"
    assert observations[1]["风向角度(°)"] is None
    assert observations[1]["降水量(mm)"] == 0
    assert observations[-1]["时间"] == "2026-12-22T13:00:00+08:00"


def test_include_deduplicates_and_preserves_mixed_cadence(skill, monkeypatch):
    page = ('var hour3data=[[{"jf":"2026122215"},{"jf":"2026122215"},{"jf":"2026122218"},'
            '{"jf":"2026122315"}]];var observe24h_data=null;')
    monkeypatch.setattr(skill, "fetch_text", lambda url: page)
    now = datetime.fromisoformat("2026-12-22T15:00:00+08:00")
    result = skill.fetch_weather_includes("101020100", ("hourly", "observations"), now=now)
    assert [row["时间"] for row in result["逐小时预报"]["记录"]] == [
        "2026-12-22T15:00:00+08:00", "2026-12-22T18:00:00+08:00",
    ]
    assert result["逐小时预报"]["记录"][0]["气温(℃)"] is None
    assert result["逐小时实况"] == {"状态": "invalid", "记录": []}


def test_include_network_failure_returns_unavailable(skill, monkeypatch):
    def fail(url):
        raise skill.httpx.ConnectError("offline")

    monkeypatch.setattr(skill, "fetch_text", fail)
    assert skill.fetch_weather_includes("101020100", ("hourly",)) == {
        "逐小时预报": {"状态": "unavailable", "记录": []},
    }
