import json
from http import HTTPStatus

import pytest
import yaml

from wrolpi import tags
from wrolpi.common import is_hardlinked, walk, get_wrolpi_config
from wrolpi.conftest import config_was_imported
from wrolpi.errors import FileGroupIsTagged, InvalidTag, UnknownTag, UsedTag
from wrolpi.files.models import FileGroup
from wrolpi.tags import TagFile, Tag


@pytest.mark.asyncio
async def test_tags_file_group_json(async_client, test_session, make_files_structure, tag_factory, example_pdf,
                                    refresh_files):
    """The tags of a file are returned in its JSON."""
    tag_one = await tag_factory()
    tag_two = await tag_factory()
    await refresh_files()
    file_group: FileGroup = test_session.query(FileGroup).one()

    file_group.add_tag(test_session, tag_one.id)
    assert file_group.__json__()['tags'] == ['one']

    file_group.add_tag(test_session, tag_two.name)
    assert file_group.__json__()['tags'] == ['one', 'two']

    file_group.untag(test_session, tag_one.id)
    assert file_group.__json__()['tags'] == ['two']

    file_group.untag(test_session, tag_two.name)
    assert file_group.__json__()['tags'] == []


@pytest.mark.asyncio
async def test_tags_model(async_client, test_session, make_files_structure, tag_factory, example_pdf):
    """Can get Tag using class methods."""
    tag1 = await tag_factory()
    # Serializers do not query; reload the Tag the factory's commit expired.
    test_session.refresh(tag1)
    assert tag1.__json__()

    assert Tag.find_by_id(test_session, tag1.id)
    assert Tag.find_by_name(test_session, tag1.name)

    assert Tag.get_by_id(test_session, 123) is None, '.get should return None with bad id'
    assert Tag.get_by_name(test_session, 'bad name') is None, '.get should return None with bad name'

    with pytest.raises(UnknownTag):
        Tag.find_by_id(test_session, 123)

    with pytest.raises(UnknownTag):
        Tag.find_by_name(test_session, 'bad name')


@pytest.mark.asyncio
async def test_tags_file_group(async_client, test_session, make_files_structure, tag_factory, video_bytes,
                               image_bytes_factory, refresh_files):
    """A FileGroup can be tagged with multiple Tags."""
    make_files_structure({
        'video.mp4': video_bytes, 'video.png': image_bytes_factory(),
    })
    await refresh_files()
    video_group: FileGroup = test_session.query(FileGroup).one()

    tag_one = await tag_factory()
    assert len(tag_one.tag_files) == 0

    video_group.add_tag(test_session, tag_one.id)
    test_session.commit()
    assert len(tag_one.tag_files) == 1
    assert sorted([i.tag.name for i in video_group.tag_files]) == ['one', ]

    tag_two = await tag_factory()
    video_group.add_tag(test_session, tag_two.id)
    test_session.commit()
    assert len(tag_one.tag_files) == 1
    assert len(tag_two.tag_files) == 1

    # Video has both tags.
    assert sorted([i.tag.name for i in video_group.tag_files]) == ['one', 'two']
    assert test_session.query(TagFile).count() == 2

    # Deleting the tag deletes the tag_file.
    test_session.delete(tag_one)
    test_session.commit()
    assert sorted([i.tag.name for i in video_group.tag_files]) == ['two', ]
    assert test_session.query(TagFile).count() == 1


@pytest.mark.asyncio
async def test_tags_config_file(test_session, test_directory, tag_factory, example_pdf, video_file, await_switches,
                                test_tags_config, refresh_files):
    """Test that the config is updated when a FileGroup is tagged."""
    await refresh_files()
    pdf: FileGroup = FileGroup.get_by_path(test_session, example_pdf)
    video: FileGroup = FileGroup.get_by_path(test_session, video_file)
    tag1 = await tag_factory()
    tag2 = await tag_factory()
    test_session.commit()
    await await_switches()
    # tags.get_tags_config().successful_import = True

    tags.save_tags_config()
    assert tag1.name in test_tags_config.read_text()
    assert tag2.name in test_tags_config.read_text()

    video.add_tag(test_session, tag1.id)
    await await_switches()
    assert str(video_file.relative_to(test_directory)) in test_tags_config.read_text()
    assert str(example_pdf.relative_to(test_directory)) not in test_tags_config.read_text()

    # Tag PDF twice.
    pdf.add_tag(test_session, tag1.id)
    pdf.add_tag(test_session, tag2.id)
    await await_switches()
    assert str(video_file.relative_to(test_directory)) in test_tags_config.read_text()
    assert str(example_pdf.relative_to(test_directory)) in test_tags_config.read_text()

    # One TagFile still exists.
    pdf.untag(test_session, tag1.id)
    await await_switches()
    assert str(video_file.relative_to(test_directory)) in test_tags_config.read_text()
    assert str(example_pdf.relative_to(test_directory)) in test_tags_config.read_text()

    # PDF is no longer tagged.
    pdf.untag(test_session, tag2.id)
    await await_switches()
    assert str(video_file.relative_to(test_directory)) in test_tags_config.read_text()
    assert str(example_pdf.relative_to(test_directory)) not in test_tags_config.read_text()

    video.untag(test_session, tag1.id)
    await await_switches()
    assert str(video_file.relative_to(test_directory)) not in test_tags_config.read_text()
    assert str(example_pdf.relative_to(test_directory)) not in test_tags_config.read_text()

    # No more tags.
    tags_config = tags.get_tags_config()
    assert isinstance(tags_config.tag_files, list) and len(tags_config.tag_files) == 0

    # Removing non-existent tag does not error.
    video.untag(test_session, tag1.id)


@pytest.mark.asyncio
async def test_tags_crud(async_client, test_session, example_pdf, assert_tags_config):
    """Test API Create/Retrieve/Update/Delete of Tags."""
    pdf = FileGroup.from_paths(test_session, example_pdf)
    test_session.add(pdf)
    test_session.commit()

    # Can get empty tags.
    request, response = await async_client.get('/api/tag')
    assert response.status_code == HTTPStatus.OK
    assert response.json['tags'] == list()

    # Tags can be created.
    content = dict(name='jardín', color='#123456')
    request, response = await async_client.post('/api/tag', content=json.dumps(content))
    assert response.status_code == HTTPStatus.CREATED
    assert_tags_config(tags={'jardín': {'color': '#123456'}})

    # The tag can be retrieved.
    request, response = await async_client.get('/api/tag')
    assert response.status_code == HTTPStatus.OK
    assert response.json['tags'] == [dict(name='jardín', color='#123456', id=1, file_group_count=0, zim_entry_count=0,
                                          channel_count=0, domain_count=0)]

    # Apply the tag to the PDF.
    tag = test_session.query(tags.Tag).one()
    pdf.add_tag(test_session, tag.name)
    test_session.commit()

    # The tag can be updated.
    content = dict(name='ガーデン', color='#000000')
    request, response = await async_client.post('/api/tag/1', content=json.dumps(content))
    assert response.status_code == HTTPStatus.OK
    request, response = await async_client.get('/api/tag')
    assert response.json['tags'] == [
        dict(name='ガーデン', color='#000000', id=1, file_group_count=1, zim_entry_count=0,
             channel_count=0, domain_count=0)]
    assert_tags_config(tags={'ガーデン': {'color': '#000000'}})

    # Tag color can be changed
    content = dict(name='ガーデン', color='#ffffff')
    request, response = await async_client.post('/api/tag/1', content=json.dumps(content))
    assert response.status_code == HTTPStatus.OK
    assert Tag.find_by_name(test_session, 'ガーデン').color == '#ffffff'

    # Conflicting names return an error.
    content = dict(name='ガーデン', color='#111111')
    request, response = await async_client.post('/api/tag', content=json.dumps(content))
    assert response.status_code == HTTPStatus.BAD_REQUEST
    assert_tags_config(tags={'ガーデン': {'color': '#ffffff'}})

    # Cannot delete Tag that is used.
    request, response = await async_client.delete('/api/tag/1')
    assert response.status_code == HTTPStatus.BAD_REQUEST

    pdf.untag(test_session, tag.id)
    test_session.commit()

    # Can delete unused Tag.
    request, response = await async_client.delete('/api/tag/1')
    assert response.status_code == HTTPStatus.NO_CONTENT

    # Config is empty.
    assert_tags_config()


@pytest.mark.asyncio
async def test_delete_tagged_file(test_session, example_pdf, tag_factory, refresh_files):
    """You cannot delete a FileGroup if it is tagged."""
    await refresh_files()
    tag = await tag_factory()

    pdf: FileGroup = test_session.query(FileGroup).one()
    pdf.add_tag(test_session, tag.id)
    test_session.commit()

    with pytest.raises(FileGroupIsTagged):
        pdf.delete()

    test_session.commit()
    assert test_session.query(FileGroup).count() == 1


def test_import_empty_tags_config(test_session, test_tags_config):
    """An empty config can be imported."""
    tags.import_tags_config()


@pytest.mark.asyncio
async def test_import_tags_config(async_client, test_session, test_directory, test_tags_config,
                                  example_singlefile):
    with test_tags_config.open('wt') as fh:
        data = dict(
            # Tag names can contain Unicode characters.
            tags={'🔫': {'color': '#123456'}},
            tag_files=[
                ['🔫', str(example_singlefile.relative_to(test_directory)), '2000-01-01 01:01:01'],
                ['🔫', 'does not exist', None],
            ],
        )
        yaml.dump(data, fh)

    assert test_session.query(tags.Tag).count() == 0, 'Expected no Tags.'
    assert test_session.query(tags.TagFile).count() == 0, 'Expected no FileGroups to be tagged.'

    # Re-initialize config with the data we just saved.
    tags.get_tags_config().initialize()

    FileGroup.from_paths(test_session, example_singlefile)
    test_session.commit()

    tags.import_tags_config()

    # '🔫' Tag was created.
    assert test_session.query(tags.Tag).count() == 1
    assert test_session.query(tags.Tag).one().name == '🔫'

    file_group: FileGroup = test_session.query(FileGroup).one()
    assert file_group.tag_files, 'File was not tagged during import.'


@pytest.mark.asyncio()
async def test_import_tags_config_batches_creation_of_missing_file_groups(async_client, test_session, test_directory,
                                                                          test_tags_config, make_files_structure,
                                                                          video_bytes):
    """Importing tags for files that are not yet in the DB must be efficient and correct.

    Regression guards for the batched-import path:
    - Each directory is scanned once and TagFiles are inserted in a single batch, not flushed once per row (the
      old per-row flush made large imports crawl at ~a dozen rows/second).
    - A file tagged by multiple Tags reuses one FileGroup.
    - Config entries for different members of the same shared-stem group (`video.mp4`, `video.info.json`) reuse a
      single FileGroup; otherwise the batch flush inserts a duplicate primary_path and aborts the whole import.
    """
    from sqlalchemy import event

    # A shared-stem video group plus several plain files, none modeled yet.
    make_files_structure({
        'video.mp4': video_bytes, 'video.info.json': '{}', 'video.png': 'image',
        **{f'file_{i}.txt': 'text' for i in range(5)},
    })

    tag_files_config = [
        # Two members of the same shared-stem group -> must resolve to one FileGroup, tagged once.
        ['a', 'video.mp4', None],
        ['a', 'video.info.json', None],
    ]
    for i in range(5):
        # Each plain file is tagged by two Tags -> one FileGroup, two TagFiles.
        tag_files_config.append(['a', f'file_{i}.txt', None])
        tag_files_config.append(['b', f'file_{i}.txt', None])
    with test_tags_config.open('wt') as fh:
        yaml.dump(dict(tags={'a': {'color': '#111111'}, 'b': {'color': '#222222'}},
                       tag_files=tag_files_config), fh)
    tags.get_tags_config().initialize()

    tag_file_inserts = 0

    def before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
        nonlocal tag_file_inserts
        if ' '.join(statement.lower().split()).startswith('insert into tag_file'):
            tag_file_inserts += 1

    engine = test_session.get_bind()
    event.listen(engine, 'before_cursor_execute', before_cursor_execute)
    try:
        # Must not raise a uniqueness error from the shared-stem group.
        tags.import_tags_config()
    finally:
        event.remove(engine, 'before_cursor_execute', before_cursor_execute)

    # One FileGroup for the shared-stem video group, plus one per plain file.
    assert test_session.query(FileGroup).count() == 1 + 5
    # The video group is tagged once; each plain file has two TagFiles.
    assert test_session.query(TagFile).count() == 1 + (5 * 2)
    # TagFiles are inserted in a single batch, not once per row.
    assert tag_file_inserts <= 2, \
        f'Expected TagFiles to be batched, got {tag_file_inserts} INSERT statements.'


@pytest.mark.asyncio()
async def test_import_tags_config_missing_file(test_session, test_directory, test_tags_config, example_singlefile):
    """A FileGroup should be created (and tagged) when a file exists, but does not yet have a FileGroup."""
    with test_tags_config.open('wt') as fh:
        data = dict(
            # Tag names can contain Unicode characters.
            tags={'🦄': {'color': '#654321'}},
            tag_files=[
                ['🦄', str(example_singlefile.relative_to(test_directory)), '2000-01-01 01:01:01'],
            ],
        )
        yaml.dump(data, fh)

    # Re-initialize config with the data we just saved.
    tags.get_tags_config().initialize()

    tags.import_tags_config()

    file_group: FileGroup = test_session.query(FileGroup).one()
    assert file_group.tag_files, 'File was not tagged during import.'


@pytest.mark.asyncio
async def test_import_tags_delete_missing(test_session, test_directory, test_tags_config, make_files_structure,
                                          tag_factory, test_zim, await_switches):
    """Tags not in the config are deleted on import, with the files and Zim entries they tag."""
    from modules.zim import lib as zim_lib

    # Create some tags, use tag1.
    tag1, tag2, tag3, tag4 = await tag_factory(), await tag_factory(), await tag_factory(), await tag_factory()
    # use tag1 for FileGroup.
    foo, = make_files_structure({'foo': 'text'})
    foo = FileGroup.from_paths(test_session, foo)
    test_session.flush([foo, ])
    foo.add_tag(test_session, tag1.id)
    # use tag4 for Zim entry.
    await zim_lib.add_tag(test_session, tag4.name, test_zim.id, 'home')
    tags.save_tags_config.activate_switch()
    await await_switches()

    # All tags were saved.
    assert tag1.name in test_tags_config.read_text()
    assert tag2.name in test_tags_config.read_text()
    assert tag3.name in test_tags_config.read_text()
    assert tag4.name in test_tags_config.read_text()

    # Delete all tags but tag3.
    config = tags.get_tags_config()
    config_dict = config.dict()
    config_dict['tags'] = {k: v for k, v in config.tags.items() if k == tag3.name}
    config.update(config_dict)
    await await_switches()
    config.initialize()
    # Tag Files and Tag Zims are untouched.  Only tag3 is left.
    assert len(config.tag_files) == 1
    assert len(config.tag_zims) == 1
    assert len(config.tags) == 1

    # Import the config.  Every Tag not in the config is deleted, used or not.
    config_was_imported(test_session, 'tags.yaml')
    tags.import_tags_config()
    assert {i.name for i in test_session.query(tags.Tag)} == {tag3.name}

    # DB is written to config with only tag3 left.
    tags.save_tags_config.activate_switch()
    await await_switches()
    assert len(config.tag_files) == 0
    assert len(config.tag_zims) == 0
    assert len(config.tags) == 1


@pytest.mark.asyncio
async def test_invalid_tag(async_client, test_session, test_directory):
    with pytest.raises(InvalidTag):
        await tags.upsert_tag(test_session, 'cannot use comma: ,', '#fff')

    with pytest.raises(InvalidTag):
        await tags.upsert_tag(test_session, 'invalid color', 'foo')

    with pytest.raises(UnknownTag):
        await tags.upsert_tag(test_session, 'Tag ID does not exist', '#fff', 1)

    with pytest.raises(InvalidTag):
        await tags.upsert_tag(test_session, '   ', '#fff')
    with pytest.raises(InvalidTag):
        tags.Tag.get_or_create_tag(test_session, ' \t')


@pytest.mark.asyncio
async def test_tag_name_whitespace_stripped(test_session, test_directory, tag_factory):
    """Leading and trailing whitespace is never part of a Tag's name."""
    await tags.upsert_tag(test_session, ' one  ', '#fff')
    tag = tags.Tag.find_by_name(test_session, 'one')
    assert tag.name == 'one'

    # Renaming strips too.
    await tags.upsert_tag(test_session, '\ttwo\n', '#fff', tag.id)
    assert tag.name == 'two'

    # A padded name finds the existing Tag rather than creating a near-duplicate.
    assert tags.Tag.get_or_create_tag(test_session, 'two ').id == tag.id
    assert tags.Tag.get_or_create_tag(test_session, ' three ').name == 'three'
    assert {i.name for i in test_session.query(tags.Tag)} == {'two', 'three'}

    # A padded name conflicts with an existing Tag.
    with pytest.raises(InvalidTag):
        await tags.upsert_tag(test_session, 'three ', '#fff', tag.id)


@pytest.mark.asyncio
async def test_tags_directory(test_session, test_directory, tag_factory, video_factory, example_pdf, await_switches,
                              refresh_files, test_wrolpi_config):
    """Test that Tag Directory is synchronized with database."""
    # Disable ffprobe json file creation to avoid unexpected files in test assertions
    get_wrolpi_config().save_ffprobe_json = False

    readme = test_directory / 'tags/README.txt'

    # Should be deleted on sync.
    (test_directory / 'tags/should be deleted').mkdir(parents=True)
    (test_directory / 'tags/cannot be deleted').mkdir(parents=True)
    (test_directory / 'tags/cannot be deleted/because of this file').touch()

    tag1, tag2 = await tag_factory('First Aid'), await tag_factory('Special/name')
    vid1 = video_factory(with_video_file=test_directory / 'vid1.mp4', with_caption_file=True, with_info_json=True,
                         with_poster_ext='jpg')
    vid2 = video_factory(with_video_file=test_directory / 'vid2.mp4', with_info_json=True)
    pdf = FileGroup.from_paths(test_session, example_pdf)
    test_session.commit()
    await await_switches()
    assert 'vid1' in str(vid1.file_group.primary_path)
    assert 'vid2' in str(vid2.file_group.primary_path)
    assert 'pdf' in str(pdf.primary_path)
    assert readme.is_file() and readme.stat().st_size > 0

    def assert_tag_links(paths: list[str]):
        for path in paths:
            path = test_directory / f'tags/{path}'
            if not path.is_file():
                raise AssertionError(f'Expected {path} to be a file')
            if not is_hardlinked(path):
                raise AssertionError(f'Expected {path} to be linked')

        # Readme should always exist.
        assert readme.is_file() and readme.stat().st_size > 0

    # Video1 tagged with First Aid and Special/name.
    vid1.add_tag(test_session, tag1.id)
    vid1.add_tag(test_session, tag2.id)
    # Video2 tagged with First Aid.
    vid2.add_tag(test_session, tag1.id)
    # PDF tagged with Special/name.
    pdf.add_tag(test_session, tag2.id)
    await await_switches()
    assert_tag_links([
        'First Aid, Special⧸name/vid1.en.vtt',
        'First Aid, Special⧸name/vid1.en.vtt',
        'First Aid, Special⧸name/vid1.info.json',
        'First Aid, Special⧸name/vid1.jpg',
        'First Aid, Special⧸name/vid1.mp4',
        'First Aid/vid2.info.json',
        'First Aid/vid2.mp4',
        'Special⧸name/pdf example.pdf',
    ])

    # Extra directories and files are deleted, if possible.
    assert len(list(walk(test_directory / 'tags'))) == 13
    assert not (test_directory / 'tags/should be deleted').exists()
    assert (test_directory / 'tags/cannot be deleted/because of this file').is_file()
    assert test_session.query(TagFile).count() == 4

    # Video1 tagged with First Aid only.
    vid1.untag(test_session, tag2.id)
    await await_switches()
    assert_tag_links([
        'First Aid/vid1.en.vtt',
        'First Aid/vid1.en.vtt',
        'First Aid/vid1.info.json',
        'First Aid/vid1.jpg',
        'First Aid/vid1.mp4',
        'First Aid/vid2.info.json',
        'First Aid/vid2.mp4',
        'Special⧸name/pdf example.pdf',
    ])
    assert len(list(walk(test_directory / 'tags'))) == 12
    assert not (test_directory / 'tags/First Aid, Special⧸name').exists()
    assert test_session.query(TagFile).count() == 3

    # PDF no longer tagged.
    pdf.untag(test_session, tag2.id)
    await await_switches()
    assert_tag_links([
        'First Aid/vid1.en.vtt',
        'First Aid/vid1.en.vtt',
        'First Aid/vid1.info.json',
        'First Aid/vid1.jpg',
        'First Aid/vid1.mp4',
        'First Aid/vid2.info.json',
        'First Aid/vid2.mp4',
    ])
    assert len(list(walk(test_directory / 'tags'))) == 10
    assert not (test_directory / 'tags/Special⧸name').exists()
    assert not (test_directory / 'tags/Special⧸name/pdf example.pdf').exists()
    assert test_session.query(TagFile).count() == 2

    # No more tagged files.
    vid1.untag(test_session, tag1.id)
    vid2.untag(test_session, tag1.id)
    await await_switches()
    assert test_session.query(TagFile).count() == 0
    # Readme, and un-deletable file and directory exist.
    assert len(list(walk(test_directory / 'tags'))) == 3
    assert (test_directory / 'tags').is_dir()
    assert not (test_directory / 'tags/First Aid').exists(), \
        f'First Aid lingers and contains: {[i.name for i in (test_directory / "tags/First Aid").iterdir()]}'

    # Only three FileGroups were created.  Tags Directory files are ignored during refresh.
    await refresh_files()
    assert test_session.query(FileGroup).count() == 3


@pytest.mark.asyncio
async def test_update_tag(test_session, test_directory, video_factory, tag_factory, await_switches):
    """Linked files in the Tag Directory are moved when the tag is renamed."""
    # Create tagged Video.
    tag = await tag_factory()
    video_factory(title='video', tag_names=[tag.name])
    test_session.commit()
    await await_switches()

    # Video file is linked in tag directory.
    assert (test_directory / 'tags').is_dir()
    assert (test_directory / 'videos/NO CHANNEL/video.mp4').is_file()
    assert (test_directory / 'tags/one/video.mp4').is_file()

    # Invalid characters are replaced during rename.
    await tags.upsert_tag(test_session, 'new/name%', tag.color, tag.id)
    await await_switches()

    # Video file was moved.
    assert (test_directory / 'tags').is_dir()
    assert (test_directory / 'videos/NO CHANNEL/video.mp4').is_file()
    assert not (test_directory / 'tags/one/video.mp4').exists()
    assert (test_directory / 'tags/new⧸name/video.mp4').is_file()


@pytest.mark.asyncio
async def test_tag_rename_with_channel(test_session, test_directory, video_factory, tag_factory,
                                       channel_factory, await_switches, await_background_tasks):
    tag = await tag_factory()
    channel = channel_factory(name='Channel Name', tag_name=tag.name)
    video_factory(title='video', channel_id=channel.id)
    test_session.commit()
    await await_switches()

    assert (test_directory / 'tags').is_dir()
    assert (test_directory / 'videos/one/Channel Name').is_dir()
    assert (test_directory / 'videos/one/Channel Name/video.mp4').is_file()

    await tag.update_tag(test_session, 'New Tag Name', None)
    await await_background_tasks()  # Wait for channel move background task to complete

    assert (test_directory / 'tags').is_dir()
    assert (test_directory / 'videos/New Tag Name/Channel Name').is_dir()
    assert (test_directory / 'videos/New Tag Name/Channel Name/video.mp4').is_file()

    # Cannot delete Tag when used by Channel.  This prevents the need to move Channel directories when Tags are deleted.
    with pytest.raises(UsedTag):
        tag.delete()


@pytest.mark.asyncio
async def test_tag_rename_downloads(async_client, test_session, tag_factory, await_background_tasks, await_switches,
                                    test_download_manager_config):
    """Renaming a Tag renames it everywhere a Download applies it, including the settings passed on to the
    Downloads (and Channels) it creates.  The rename is committed with the request, saved to the config, and leaves
    the database writable."""
    from wrolpi.db import get_db_session
    from wrolpi.downloader import Download
    tag, other = await tag_factory('one'), await tag_factory('two')
    test_session.add_all([
        Download(url='https://example.com/playlist', downloader='video_channel', tag_names=['one', 'two'],
                 settings=dict(tag_names=['two', 'one'], channel_tag_name=['one'], video_resolutions=['720p'])),
        Download(url='https://example.com/other', downloader='video_channel', tag_names=['two'],
                 settings=dict(tag_names=['two'], channel_tag_name=['two'])),
    ])
    test_session.commit()

    content = dict(name='New Name', color=tag.color)
    request, response = await async_client.post(f'/api/tag/{tag.id}', content=json.dumps(content))
    assert response.status_code == HTTPStatus.OK
    await await_background_tasks()

    # Read what was committed, not what a session holds.
    with get_db_session() as session:
        downloads = {i.url: (i.tag_names, i.settings) for i in session.query(Download)}
    assert downloads == {
        'https://example.com/playlist': (['New Name', 'two'], dict(tag_names=['two', 'New Name'],
                                                                   channel_tag_name=['New Name'],
                                                                   video_resolutions=['720p'])),
        'https://example.com/other': (['two'], dict(tag_names=['two'], channel_tag_name=['two'])),
    }

    await await_switches()
    config = yaml.load(test_download_manager_config.read_text(), Loader=yaml.Loader)
    playlist, = [i for i in config['downloads'] if i['url'] == 'https://example.com/playlist']
    assert playlist['tag_names'] == ['New Name', 'two']
    assert playlist['settings']['channel_tag_name'] == ['New Name']

    # Nothing holds the write lock.
    request, response = await async_client.post('/api/tag', content=json.dumps(dict(name='three', color='#000000')))
    assert response.status_code == HTTPStatus.CREATED


@pytest.mark.asyncio
async def test_tags_directory_file_replaced(test_session, test_directory, tag_factory, video_bytes, await_switches):
    """Tags directory hardlinks should update when source file is replaced."""
    from wrolpi import tags as tags_module

    # Create a video file and its FileGroup.
    video_file = test_directory / 'video.mp4'
    video_file.write_bytes(video_bytes)
    fg = FileGroup.from_paths(test_session, video_file)
    test_session.add(fg)
    test_session.commit()
    original_inode = video_file.stat().st_ino

    # Tag the FileGroup.
    tag = await tag_factory('favorite')
    fg.add_tag(test_session, tag.id)
    await await_switches()

    # Verify hardlink points to original inode.
    tag_link = test_directory / 'tags' / tag.name / video_file.name
    assert tag_link.is_file(), 'Tag link should exist'
    assert tag_link.stat().st_ino == original_inode, 'Hardlink should point to original file'

    # Replace the source file (same name, different inode).
    video_file.unlink()
    video_file.write_bytes(b'new content')
    new_inode = video_file.stat().st_ino
    assert new_inode != original_inode, 'New file should have different inode'

    # Sync and verify hardlink points to new inode.
    tags_module.sync_tags_directory()
    assert tag_link.stat().st_ino == new_inode, 'Hardlink should point to new file after sync'


@pytest.mark.asyncio
async def test_tags_directory_partial_file_deleted(test_session, test_directory, tag_factory, video_bytes,
                                                   image_bytes_factory, await_switches):
    """When one file in a FileGroup is deleted, its hardlink should be removed."""
    from wrolpi import tags as tags_module

    # Create a video with poster.
    video_file = test_directory / 'video.mp4'
    poster_file = test_directory / 'video.jpg'
    video_file.write_bytes(video_bytes)
    poster_file.write_bytes(image_bytes_factory())

    fg = FileGroup.from_paths(test_session, video_file, poster_file)
    test_session.add(fg)
    test_session.commit()

    # Tag the FileGroup.
    tag = await tag_factory('favorite')
    fg.add_tag(test_session, tag.id)
    await await_switches()

    # Verify both hardlinks exist.
    video_link = test_directory / 'tags' / tag.name / 'video.mp4'
    poster_link = test_directory / 'tags' / tag.name / 'video.jpg'
    assert video_link.is_file()
    assert poster_link.is_file()

    # Delete the poster file from source (partial deletion).
    poster_file.unlink()

    # Sync and verify poster hardlink is removed, video link preserved.
    tags_module.sync_tags_directory()
    assert video_link.is_file(), 'Video link should still exist'
    assert not poster_link.exists(), 'Poster link should be removed after source deleted'


@pytest.mark.asyncio
async def test_tags_directory_all_files_deleted(test_session, test_directory, tag_factory, video_bytes,
                                                image_bytes_factory, await_switches):
    """When ALL files in a FileGroup are deleted, hardlinks should be preserved."""
    from wrolpi import tags as tags_module

    # Create a video with poster.
    video_file = test_directory / 'video.mp4'
    poster_file = test_directory / 'video.jpg'
    video_file.write_bytes(video_bytes)
    poster_file.write_bytes(image_bytes_factory())

    fg = FileGroup.from_paths(test_session, video_file, poster_file)
    test_session.add(fg)
    test_session.commit()

    # Tag the FileGroup.
    tag = await tag_factory('favorite')
    fg.add_tag(test_session, tag.id)
    await await_switches()

    # Verify both hardlinks exist.
    video_link = test_directory / 'tags' / tag.name / 'video.mp4'
    poster_link = test_directory / 'tags' / tag.name / 'video.jpg'
    assert video_link.is_file()
    assert poster_link.is_file()

    # Delete ALL source files.
    video_file.unlink()
    poster_file.unlink()

    # Sync and verify ALL hardlinks are preserved (safety measure).
    tags_module.sync_tags_directory()
    assert video_link.is_file(), 'Video link should be preserved when all sources deleted'
    assert poster_link.is_file(), 'Poster link should be preserved when all sources deleted'


@pytest.mark.asyncio
async def test_tags_directory_tagged_file_group_deleted(async_client, test_session, test_directory, tag_factory,
                                                        video_bytes, image_bytes_factory, await_switches):
    """Deleting a tagged FileGroup removes its Tags Directory links, but never a file that is not one of them."""
    video_file = test_directory / 'video.mp4'
    poster_file = test_directory / 'video.jpg'
    video_file.write_bytes(video_bytes)
    poster_file.write_bytes(image_bytes_factory())
    fg = FileGroup.from_paths(test_session, video_file, poster_file)
    test_session.add(fg)
    test_session.commit()

    tag = await tag_factory('favorite')
    fg.add_tag(test_session, tag.id)
    test_session.commit()
    await await_switches()

    video_link = test_directory / 'tags' / tag.name / 'video.mp4'
    poster_link = test_directory / 'tags' / tag.name / 'video.jpg'
    assert video_link.is_file() and poster_link.is_file()
    # The poster link was replaced with a different file; it is not this FileGroup's link.
    poster_link.unlink()
    poster_link.write_bytes(b'not a link')

    body = dict(file_group_ids=[fg.id], force=True)
    request, response = await async_client.post('/api/files/delete_groups', content=json.dumps(body))
    assert response.status_code == HTTPStatus.NO_CONTENT
    await await_switches()

    assert not video_file.exists() and not poster_file.exists()
    assert not video_link.exists(), 'The link to the deleted file should be removed'
    assert poster_link.read_bytes() == b'not a link', 'A file that is not a link to the FileGroup is kept'


@pytest.mark.asyncio
async def test_tags_directory_emptied_by_file_group_delete(async_client, test_session, test_directory, tag_factory,
                                                           video_bytes, await_switches):
    """Deleting the only FileGroup of a Tag removes the Tag's emptied directory from the Tags Directory."""
    video_file = test_directory / 'video.mp4'
    video_file.write_bytes(video_bytes)
    fg = FileGroup.from_paths(test_session, video_file)
    test_session.add(fg)
    test_session.commit()

    tag = await tag_factory('favorite')
    fg.add_tag(test_session, tag.id)
    test_session.commit()
    await await_switches()
    assert (test_directory / 'tags' / tag.name / 'video.mp4').is_file()

    body = dict(file_group_ids=[fg.id], force=True)
    request, response = await async_client.post('/api/files/delete_groups', content=json.dumps(body))
    assert response.status_code == HTTPStatus.NO_CONTENT
    await await_switches()

    assert not (test_directory / 'tags' / tag.name).exists()


@pytest.mark.asyncio
@pytest.mark.parametrize('delete_directory', [False, True])
async def test_tags_directory_tagged_path_deleted(async_client, test_session, test_directory, tag_factory,
                                                  video_bytes, image_bytes_factory, await_switches, delete_directory):
    """Force-deleting a tagged file (or its directory) by path removes the deleted files' Tags Directory links."""
    directory = test_directory / 'videos'
    directory.mkdir()
    video_file = directory / 'video.mp4'
    poster_file = directory / 'video.jpg'
    video_file.write_bytes(video_bytes)
    poster_file.write_bytes(image_bytes_factory())
    fg = FileGroup.from_paths(test_session, video_file, poster_file)
    test_session.add(fg)
    test_session.commit()

    tag = await tag_factory('favorite')
    fg.add_tag(test_session, tag.id)
    test_session.commit()
    await await_switches()

    video_link = test_directory / 'tags' / tag.name / 'video.mp4'
    poster_link = test_directory / 'tags' / tag.name / 'video.jpg'
    assert video_link.is_file() and poster_link.is_file()

    # Delete the whole directory, or only the poster.
    body = dict(paths=['videos' if delete_directory else 'videos/video.jpg'], force=True)
    request, response = await async_client.post('/api/files/delete', content=json.dumps(body))
    assert response.status_code == HTTPStatus.NO_CONTENT
    await await_switches()

    assert not poster_link.exists(), 'The link to the deleted file should be removed'
    if delete_directory:
        assert not video_link.exists(), 'The link to the deleted file should be removed'
    else:
        assert video_link.is_file() and video_link.samefile(video_file), 'The link of a kept file is kept'


@pytest.mark.asyncio
async def test_tags_directory_disabled(test_session, test_directory, tag_factory, video_factory, await_switches):
    """Test that Tag Directory is NOT synchronized when tags_directory setting is disabled."""
    tags_dir = test_directory / 'tags'

    # Disable the tags_directory setting.
    wrolpi_config = get_wrolpi_config()
    wrolpi_config.tags_directory = False

    # Create a tag and tag a video.
    tag = await tag_factory()
    video = video_factory(with_video_file=test_directory / 'video.mp4')
    video.add_tag(test_session, tag.id)
    test_session.commit()
    await await_switches()

    # Tags directory should NOT be created because the setting is disabled.
    assert not tags_dir.exists(), 'Tags directory should not exist when tags_directory setting is disabled'

    # Enable the setting and sync again.
    wrolpi_config.tags_directory = True
    tags.sync_tags_directory()

    # Now the tags directory should exist with the linked file.
    assert tags_dir.is_dir(), 'Tags directory should exist after enabling setting'
    assert (tags_dir / tag.name / 'video.mp4').is_file(), 'Video should be linked in tags directory'


@pytest.mark.asyncio
async def test_get_recent_tags(test_session, make_files_structure, tag_factory, video_bytes, image_bytes_factory,
                               refresh_files):
    """Recent tags are returned in order of most recently used."""
    from datetime import timedelta
    from wrolpi.dates import now as dates_now

    make_files_structure({'a.mp4': video_bytes, 'b.mp4': video_bytes, 'c.mp4': video_bytes})
    await refresh_files()
    file_groups = test_session.query(FileGroup).order_by(FileGroup.primary_path).all()

    tag1 = await tag_factory('alpha')
    tag2 = await tag_factory('beta')
    tag3 = await tag_factory('gamma')

    base = dates_now()
    tf1 = file_groups[0].add_tag(test_session, tag1.id)
    tf1.created_at = base - timedelta(hours=3)
    tf2 = file_groups[1].add_tag(test_session, tag2.id)
    tf2.created_at = base - timedelta(hours=1)
    tf3 = file_groups[2].add_tag(test_session, tag3.id)
    tf3.created_at = base
    test_session.commit()

    result = tags.get_recent_tags(test_session, limit=5)
    assert result == ['gamma', 'beta', 'alpha']

    # Limit is respected.
    result = tags.get_recent_tags(test_session, limit=2)
    assert result == ['gamma', 'beta']


@pytest.mark.asyncio
async def test_get_overlapping_tags(test_session, make_files_structure, tag_factory, video_bytes, refresh_files):
    """Tags that frequently overlap with a given tag are returned."""
    make_files_structure({'a.mp4': video_bytes, 'b.mp4': video_bytes})
    await refresh_files()
    file_groups = test_session.query(FileGroup).order_by(FileGroup.primary_path).all()

    tag1 = await tag_factory('alpha')
    tag2 = await tag_factory('beta')
    tag3 = await tag_factory('gamma')

    # Both files tagged with alpha and beta.
    file_groups[0].add_tag(test_session, tag1.id)
    file_groups[0].add_tag(test_session, tag2.id)
    file_groups[0].add_tag(test_session, tag3.id)
    file_groups[1].add_tag(test_session, tag1.id)
    file_groups[1].add_tag(test_session, tag2.id)
    test_session.commit()

    result = tags.get_overlapping_tags(test_session, 'alpha')
    # beta overlaps with alpha twice, gamma once.
    assert result == ['beta', 'gamma']


@pytest.mark.asyncio
async def test_get_overlapping_tags_empty(test_session, tag_factory):
    """No overlaps returns an empty list."""
    await tag_factory('lonely')
    result = tags.get_overlapping_tags(test_session, 'lonely')
    assert result == []


@pytest.mark.asyncio
async def test_recent_tags_api(async_client, test_session, make_files_structure, tag_factory, video_bytes,
                               refresh_files):
    """The recent tags API endpoint returns tag names."""
    make_files_structure({'a.mp4': video_bytes})
    await refresh_files()
    fg = test_session.query(FileGroup).one()
    tag1 = await tag_factory('alpha')
    fg.add_tag(test_session, tag1.id)
    test_session.commit()

    _, response = await async_client.get('/api/tag/recent')
    assert response.status == 200
    body = response.json
    assert 'alpha' in body['tag_names']


@pytest.mark.asyncio
async def test_get_overlapping_tags_multiple(test_session, make_files_structure, tag_factory, video_bytes,
                                             refresh_files):
    """When multiple tag names are provided, only tags overlapping with ALL given tags are returned."""
    make_files_structure({'a.mp4': video_bytes, 'b.mp4': video_bytes, 'c.mp4': video_bytes})
    await refresh_files()
    file_groups = test_session.query(FileGroup).order_by(FileGroup.primary_path).all()

    tag1 = await tag_factory('alpha')
    tag2 = await tag_factory('beta')
    tag3 = await tag_factory('gamma')
    tag4 = await tag_factory('delta')

    # File a: alpha, beta, gamma
    file_groups[0].add_tag(test_session, tag1.id)
    file_groups[0].add_tag(test_session, tag2.id)
    file_groups[0].add_tag(test_session, tag3.id)
    # File b: alpha, beta, delta
    file_groups[1].add_tag(test_session, tag1.id)
    file_groups[1].add_tag(test_session, tag2.id)
    file_groups[1].add_tag(test_session, tag4.id)
    # File c: alpha, gamma
    file_groups[2].add_tag(test_session, tag1.id)
    file_groups[2].add_tag(test_session, tag3.id)
    test_session.commit()

    # Overlapping with both alpha AND beta: gamma (file a), delta (file b).
    result = tags.get_overlapping_tags(test_session, ['alpha', 'beta'])
    assert set(result) == {'gamma', 'delta'}

    # Overlapping with both alpha AND gamma: beta (file a only, since file c has no beta).
    result = tags.get_overlapping_tags(test_session, ['alpha', 'gamma'])
    assert 'beta' in result


@pytest.mark.asyncio
async def test_get_overlapping_tags_no_limit(test_session, make_files_structure, tag_factory, video_bytes,
                                             refresh_files):
    """When limit is None, all overlapping tags are returned."""
    make_files_structure({'a.mp4': video_bytes})
    await refresh_files()
    fg = test_session.query(FileGroup).one()

    tag1 = await tag_factory('alpha')
    tags_list = []
    for i in range(10):
        t = await tag_factory(f'tag{i}')
        tags_list.append(t)

    fg.add_tag(test_session, tag1.id)
    for t in tags_list:
        fg.add_tag(test_session, t.id)
    test_session.commit()

    # Default limit of 5 returns only 5.
    result = tags.get_overlapping_tags(test_session, 'alpha')
    assert len(result) == 5

    # No limit returns all 10.
    result = tags.get_overlapping_tags(test_session, 'alpha', limit=None)
    assert len(result) == 10


@pytest.mark.asyncio
async def test_overlapping_tags_multi_api(async_client, test_session, make_files_structure, tag_factory, video_bytes,
                                          refresh_files):
    """The /api/tag endpoint supports optional tag_names query params to return overlapping tags."""
    make_files_structure({'a.mp4': video_bytes, 'b.mp4': video_bytes})
    await refresh_files()
    file_groups = test_session.query(FileGroup).order_by(FileGroup.primary_path).all()

    tag1 = await tag_factory('alpha')
    tag2 = await tag_factory('beta')
    tag3 = await tag_factory('gamma')

    # File a: alpha, beta, gamma
    file_groups[0].add_tag(test_session, tag1.id)
    file_groups[0].add_tag(test_session, tag2.id)
    file_groups[0].add_tag(test_session, tag3.id)
    # File b: alpha, beta
    file_groups[1].add_tag(test_session, tag1.id)
    file_groups[1].add_tag(test_session, tag2.id)
    test_session.commit()

    # Multiple tag_names returns overlapping tags alongside full tags list.
    _, response = await async_client.get('/api/tag?tag_names=alpha&tag_names=beta')
    assert response.status == 200
    assert response.json['overlapping_tag_names'] == ['gamma']
    assert 'tags' in response.json

    # Single tag_name still works.
    _, response = await async_client.get('/api/tag?tag_names=alpha')
    assert response.status == 200
    assert 'beta' in response.json['overlapping_tag_names']
    assert 'tags' in response.json

    # No tag_names returns tags without overlapping_tag_names.
    _, response = await async_client.get('/api/tag')
    assert response.status == 200
    assert 'tags' in response.json
    assert 'overlapping_tag_names' not in response.json
