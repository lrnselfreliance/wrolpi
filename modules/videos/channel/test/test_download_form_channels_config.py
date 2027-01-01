from http import HTTPStatus

import pytest
import yaml


@pytest.mark.asyncio
async def test_channel_download_from_form_is_saved_to_channels_config(
        async_client, test_session, channel_factory, test_channels_config, await_switches):
    """Creating a recurring channel download from the download form saves it in channels.yaml."""
    channel = channel_factory(url='https://example.com/channel/one', name='One')
    test_session.commit()

    _, response = await async_client.post('/api/download', json={
        'urls': [channel.url],
        'downloader': 'video',
        'frequency': 604800,
    })
    assert response.status_code == HTTPStatus.CREATED, response.json
    await await_switches()

    saved = yaml.safe_load(test_channels_config.read_text()) or {}
    channels = saved.get('channels') or []
    match = [c for c in channels if c.get('url') == channel.url]
    assert match, saved
    downloads = match[0].get('downloads') or []
    assert any(d.get('url') == channel.url for d in downloads), match[0]
