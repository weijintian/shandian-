import os
import pytest
from fastapi import HTTPException
for key in ("SECRET_KEY","ADMIN_PASSWORD","DOUYIN_WEBHOOK_TOKEN"):
    os.environ.setdefault(key,"isolated-video-tests")
from backend import video_relay as relay


@pytest.mark.parametrize("values",[{"prompt":" "},{"ratio":"bad"},{"duration":8},{"image":"https://example.org/x"}])
def test_reject_inputs(values):
    with pytest.raises(HTTPException):
        relay.payload(relay.Video(**{"prompt":"room",**values}),relay.MODEL)


def test_default_request():
    data=relay.payload(relay.Video(prompt=" room "),relay.MODEL)
    assert data==dict(model=relay.MODEL,prompt="room",duration=5,aspect_ratio="9:16")
    assert "cipher" not in relay.public(dict(origin=relay.DEFAULT,model=relay.MODEL,models=[],cipher="secret"))


@pytest.mark.parametrize("url",["http://example.org","https://127.0.0.1","https://[::1]","https://example.org@127.0.0.1"])
def test_restricted_destination(url):
    with pytest.raises(HTTPException):
        relay.destination(url,True)

def test_story_chunks_and_references():
    text="\n---\n".join(["甲"*3200,"乙"*3300,"丙"*3400])
    shots=relay.shots(relay.Video(prompt=text,duration=30))
    assert [len(x.prompt) for x in shots]==[3200,3300,3400]
    assert all(x.duration==10 for x in shots)
    assert "".join(relay.split_story("x"*25000,3))=="x"*25000
    for video in [relay.Video(prompt="abc",duration=30,references=[1]),relay.Video(prompt="x"*30001)]:
        with pytest.raises(HTTPException):
            relay.shots(video)


def test_bad_picture_data():
    from backend.image_studio import checked_picture
    with pytest.raises(HTTPException):
        checked_picture(b"not an image")


@pytest.mark.parametrize("seconds,count",[(20,2),(30,3)])
def test_auto_movie(seconds,count):
    prompt="展示红礼服主持人在门店迎宾。"
    clips=relay.shots(relay.Video(prompt=prompt,duration=seconds,image="same"))
    assert len(clips)==count and len({c.prompt for c in clips})==count
    assert all(c.duration==10 and c.image=="same" and prompt in c.prompt for c in clips)
    assert sum(c.duration for c in clips)==seconds
