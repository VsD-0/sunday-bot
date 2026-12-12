import main


def test_is_youtube_url():
    assert main.is_youtube_url("https://www.youtube.com/watch?v=x")
    assert main.is_youtube_url("https://youtu.be/x")
    assert not main.is_youtube_url("https://evil.example/watch?v=x")
    assert not main.is_youtube_url("https://youtube.com.evil.example/x")
