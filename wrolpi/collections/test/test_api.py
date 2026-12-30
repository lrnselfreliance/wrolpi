"""Tests for Collection API endpoints."""
from http import HTTPStatus

import pytest
from sqlalchemy import text as sa_text

from modules.archive.models import Archive
from wrolpi.collections.models import Collection


class TestCollectionsAPI:
    """Test the GET /api/collections endpoint."""

    @pytest.mark.asyncio
    async def test_get_collections_for_domains(
            self, async_client, test_session
    ):
        """Test that GET /api/collections?kind=domain returns domain collections."""
        # Create a test domain collection
        collection = Collection(name='example.com', kind='domain')
        test_session.add(collection)
        test_session.commit()

        # Make the request
        request, response = await async_client.get('/api/collections?kind=domain')

        # Check response
        assert response.status_code == HTTPStatus.OK
        data = response.json

        # Check basic response structure
        assert 'collections' in data
        assert 'totals' in data

        # Check collections
        assert len(data['collections']) == 1
        assert data['collections'][0]['name'] == 'example.com'
        assert data['collections'][0]['kind'] == 'domain'

        # Check totals
        assert data['totals']['collections'] == 1

    @pytest.mark.asyncio
    async def test_get_collections_for_channels(
            self, async_client, test_session
    ):
        """Test that GET /api/collections?kind=channel returns channel collections."""
        from pathlib import Path

        # Create a test channel collection
        collection = Collection(
            name='Test Channel',
            kind='channel',
            directory=Path('/media/wrolpi/videos/test')
        )
        test_session.add(collection)
        test_session.commit()

        # Make the request
        request, response = await async_client.get('/api/collections?kind=channel')

        # Check response
        assert response.status_code == HTTPStatus.OK
        data = response.json

        # Check collections
        assert len(data['collections']) == 1
        assert data['collections'][0]['name'] == 'Test Channel'
        assert data['collections'][0]['kind'] == 'channel'

    @pytest.mark.asyncio
    async def test_get_collections_without_kind(
            self, async_client, test_session
    ):
        """Test that GET /api/collections without kind parameter returns all collections."""
        # Create test collections of different kinds
        domain = Collection(name='example.com', kind='domain')
        channel = Collection(name='Test Channel', kind='channel')
        test_session.add_all([domain, channel])
        test_session.commit()

        # Make the request without kind parameter
        request, response = await async_client.get('/api/collections')

        # Check response
        assert response.status_code == HTTPStatus.OK
        data = response.json

        # Should have both collections
        assert len(data['collections']) == 2
        assert data['totals']['collections'] == 2

    @pytest.mark.asyncio
    async def test_get_empty_collections(
            self, async_client, test_session
    ):
        """Test that GET /api/collections returns empty when no collections exist."""
        # Don't create any collections

        # Make the request
        request, response = await async_client.get('/api/collections?kind=domain')

        # Check response
        assert response.status_code == HTTPStatus.OK
        data = response.json

        # Should have empty collections
        assert len(data['collections']) == 0
        assert data['totals']['collections'] == 0

    @pytest.mark.asyncio
    async def test_get_collections_includes_video_count_for_channels(
            self, async_client, test_session, test_directory, channel_factory, video_factory
    ):
        """Test that GET /api/collections?kind=channel includes video statistics."""
        # Create a channel using the factory
        channel = channel_factory(name="Test Channel")
        test_session.flush()

        # Create a video in the channel
        video = video_factory(channel_id=channel.id, with_video_file=True)
        test_session.commit()

        # Make the request
        request, response = await async_client.get('/api/collections?kind=channel')

        # Check response includes video statistics
        assert response.status_code == HTTPStatus.OK
        data = response.json

        # Find our test channel
        test_channel_data = next(c for c in data['collections'] if c['name'] == "Test Channel")

        # Should have video_count and total_size
        assert 'video_count' in test_channel_data
        assert test_channel_data['video_count'] == 1
        assert 'total_size' in test_channel_data
        assert test_channel_data['total_size'] > 0


    @pytest.mark.asyncio
    async def test_get_collections_includes_item_count_for_author(
            self, async_client, test_session, test_directory
    ):
        """Test that GET /api/collections?kind=author returns correct item_count from CollectionItem rows."""
        from modules.docs.lib import get_or_create_author_collection
        from wrolpi.files.models import FileGroup

        # Create an author collection with a file group added to it.
        author_col = get_or_create_author_collection(test_session, 'John Smith')
        path = test_directory / 'test_doc.pdf'
        path.write_bytes(b'%PDF-1.4 test')
        fg = FileGroup.from_paths(test_session, path)
        test_session.flush()
        author_col.add_file_group(fg, session=test_session)
        test_session.commit()

        # Make the request.
        request, response = await async_client.get('/api/collections?kind=author')

        assert response.status_code == HTTPStatus.OK
        data = response.json

        author_data = next(c for c in data['collections'] if c['name'] == 'John Smith')
        assert author_data['item_count'] == 1, \
            f'Author collection should report 1 item, got {author_data["item_count"]}'


class TestCollectionTagInfoAPI:
    """Test the POST /api/collections/<id>/tag_info endpoint."""

    @pytest.mark.asyncio
    async def test_get_tag_info_suggests_directory(
            self, async_client, test_session, test_directory, test_wrolpi_config
    ):
        """Test that tag_info endpoint suggests a directory for a domain collection."""
        # Configure template to include tag
        from wrolpi.common import get_wrolpi_config
        config = get_wrolpi_config()
        config.update({'archive_destination': 'archive/%(domain_tag)s/%(domain)s'})

        # Create a domain collection
        collection = Collection(
            name='example.com',
            kind='domain',
            directory=test_directory / 'archive' / 'example.com'
        )
        test_session.add(collection)
        test_session.commit()

        # Request tag info
        request, response = await async_client.post(
            f'/api/collections/{collection.id}/tag_info',
            json={'tag_name': 'WROL'}
        )

        # Check response
        assert response.status_code == HTTPStatus.OK
        data = response.json

        # Should suggest a directory with the tag
        assert 'suggested_directory' in data
        assert 'WROL' in data['suggested_directory']
        assert 'example.com' in data['suggested_directory']

        # Should not have a conflict
        assert data['conflict'] is False
        assert data['conflict_message'] is None

    @pytest.mark.asyncio
    async def test_get_tag_info_detects_domain_conflict(
            self, async_client, test_session, test_directory, test_wrolpi_config
    ):
        """Test that tag_info detects conflicts with existing domain collections."""
        # Configure template to include tag
        from wrolpi.common import get_wrolpi_config
        config = get_wrolpi_config()
        config.update({'archive_destination': 'archive/%(domain_tag)s/%(domain)s'})

        # Create two domain collections
        collection1 = Collection(
            name='example.com',
            kind='domain',
            directory=test_directory / 'archive' / 'example.com'
        )
        collection2 = Collection(
            name='other.com',
            kind='domain',
            directory=test_directory / 'archive' / 'WROL' / 'other.com'
        )
        test_session.add_all([collection1, collection2])
        test_session.commit()

        # Request tag info for collection1 with a tag that would conflict with collection2
        request, response = await async_client.post(
            f'/api/collections/{collection1.id}/tag_info',
            json={'tag_name': 'WROL'}
        )

        # Check response
        assert response.status_code == HTTPStatus.OK
        data = response.json

        # Should suggest archive/WROL/example.com
        assert 'suggested_directory' in data
        assert 'WROL' in data['suggested_directory']
        assert 'example.com' in data['suggested_directory']

        # Should not have a conflict (different names, different directories)
        assert data['conflict'] is False

    @pytest.mark.asyncio
    async def test_get_tag_info_allows_channel_domain_same_directory(
            self, async_client, test_session, test_directory, channel_factory, test_wrolpi_config
    ):
        """Test that channel and domain collections can share directories."""
        # Configure template to include tag
        from wrolpi.common import get_wrolpi_config
        config = get_wrolpi_config()
        config.update({'archive_destination': 'archive/%(domain_tag)s/%(domain)s'})

        # Create a channel collection
        channel = channel_factory(name='test', directory=test_directory / 'videos' / 'WROL' / 'test')
        test_session.flush()

        # Create a domain collection with a different directory
        domain = Collection(
            name='example.com',
            kind='domain',
            directory=test_directory / 'archive' / 'example.com'
        )
        test_session.add(domain)
        test_session.commit()

        # Request tag info for domain
        request, response = await async_client.post(
            f'/api/collections/{domain.id}/tag_info',
            json={'tag_name': 'WROL'}
        )

        # Check response
        assert response.status_code == HTTPStatus.OK
        data = response.json

        # Should not have a conflict (different kinds can share)
        assert data['conflict'] is False

    @pytest.mark.asyncio
    async def test_get_tag_info_detects_exact_directory_conflict(
            self, async_client, test_session, test_directory, test_wrolpi_config
    ):
        """Test that tag_info detects conflicts when suggested directory exactly matches existing collection."""
        # Configure template to include tag
        from wrolpi.common import get_wrolpi_config
        config = get_wrolpi_config()
        config.update({'archive_destination': 'archive/%(domain_tag)s/%(domain)s'})

        # Create two domain collections with different names but where one's suggested directory
        # would conflict with the other's existing directory
        # collection1 is already in the "WROL" tagged location
        collection1 = Collection(
            name='conflicting.com',
            kind='domain',
            directory=test_directory / 'archive' / 'WROL' / 'example.com'
        )
        # collection2 is named example.com and would want to move to archive/WROL/example.com when tagged
        collection2 = Collection(
            name='example.com',
            kind='domain',
            directory=test_directory / 'archive' / 'example.com'
        )
        test_session.add_all([collection1, collection2])
        test_session.commit()

        # Request tag info for collection2 with a tag that would create the same directory as collection1
        request, response = await async_client.post(
            f'/api/collections/{collection2.id}/tag_info',
            json={'tag_name': 'WROL'}
        )

        # Check response
        assert response.status_code == HTTPStatus.OK
        data = response.json

        # Should suggest archive/WROL/example.com
        assert 'suggested_directory' in data
        assert 'WROL' in data['suggested_directory']
        assert 'example.com' in data['suggested_directory']

        # Should have a conflict (same directory as collection1)
        assert data['conflict'] is True
        assert data['conflict_message'] is not None
        assert 'conflicting.com' in data['conflict_message']

    @pytest.mark.asyncio
    async def test_get_tag_info_unknown_collection(
            self, async_client, test_session
    ):
        """Test that tag_info returns 404 for unknown collection."""
        # Request tag info for non-existent collection
        request, response = await async_client.post(
            '/api/collections/99999/tag_info',
            json={'tag_name': 'WROL'}
        )

        # Check response
        assert response.status_code == HTTPStatus.NOT_FOUND
        data = response.json
        assert 'error' in data


class TestCollectionDeletion:
    """Test the DELETE /api/collections/<id> endpoint."""

    @pytest.mark.asyncio
    async def test_delete_domain_collection_orphans_archives(
            self, async_client, test_session, test_directory
    ):
        """Test that deleting a domain collection orphans its archives."""
        from modules.archive.models import Archive
        from wrolpi.files.models import FileGroup

        # Create a domain collection
        collection = Collection(
            name='example.com',
            kind='domain',
            directory=test_directory / 'archive' / 'example.com'
        )
        test_session.add(collection)
        test_session.flush()

        # Create file groups and archives for this domain
        archive_dir = test_directory / 'archive' / 'example.com'
        fg1 = FileGroup(directory=archive_dir,
                        primary_path=archive_dir / 'page1.html',
                        url='https://example.com/page1')
        fg2 = FileGroup(directory=archive_dir,
                        primary_path=archive_dir / 'page2.html',
                        url='https://example.com/page2')
        test_session.add_all([fg1, fg2])
        test_session.flush()

        archive1 = Archive(file_group_id=fg1.id, collection_id=collection.id)
        archive2 = Archive(file_group_id=fg2.id, collection_id=collection.id)
        test_session.add_all([archive1, archive2])
        test_session.commit()

        collection_id = collection.id

        # Verify archives are associated with the collection
        assert test_session.query(Archive).filter_by(collection_id=collection_id).count() == 2

        # Delete the collection
        request, response = await async_client.delete(f'/api/collections/{collection_id}')

        # Check response
        assert response.status_code == HTTPStatus.NO_CONTENT

        # Verify collection is deleted
        assert test_session.query(Collection).filter_by(id=collection_id).count() == 0

        # Verify archives are orphaned (collection_id is NULL) but still exist
        orphaned_archives = test_session.query(Archive).filter_by(collection_id=None).all()
        assert len(orphaned_archives) == 2
        assert {a.id for a in orphaned_archives} == {archive1.id, archive2.id}

        # Verify archives still exist in total
        assert test_session.query(Archive).count() == 2

    @pytest.mark.asyncio
    async def test_delete_domain_collection_clears_archive_data_domain(
            self, async_client, test_session, archive_factory
    ):
        """An Archive orphaned by deleting its Domain no longer reports that Domain in its data; an Archive of
        another Domain keeps its own."""
        archive = archive_factory(domain='example.com', title='One', url='https://example.com/1')
        other = archive_factory(domain='other.org', title='Two', url='https://other.org/2')
        test_session.commit()
        archive_id, other_id, collection_id = archive.id, other.id, archive.collection_id
        expected_data = dict(archive.file_group.data, domain=None)
        assert archive.file_group.data['domain'] == 'example.com'

        request, response = await async_client.delete(f'/api/collections/{collection_id}')
        assert response.status_code == HTTPStatus.NO_CONTENT

        test_session.expire_all()
        archive = Archive.find_by_id(test_session, archive_id)
        assert archive.collection_id is None
        # Only the domain changes; the Archive's file names are kept.
        assert archive.file_group.data == expected_data
        assert expected_data['singlefile_path']

        request, response = await async_client.get(f'/api/archive/{archive_id}')
        assert response.status_code == HTTPStatus.OK
        assert response.json['file_group']['data']['domain'] is None

        other = Archive.find_by_id(test_session, other_id)
        assert other.collection_id is not None
        assert other.file_group.data['domain'] == 'other.org'

    @pytest.mark.asyncio
    async def test_delete_unknown_collection(
            self, async_client, test_session
    ):
        """Test that deleting unknown collection returns 404."""
        # Try to delete non-existent collection
        request, response = await async_client.delete('/api/collections/99999')

        # Check response
        assert response.status_code == HTTPStatus.NOT_FOUND
        data = response.json
        assert 'error' in data

    @pytest.mark.asyncio
    async def test_delete_channel_collection(
            self, async_client, test_session, test_directory, channel_factory
    ):
        """Test that deleting a channel collection works."""
        # Create a channel collection
        channel = channel_factory(name='test', directory=test_directory / 'videos' / 'test')
        test_session.commit()

        collection_id = channel.collection.id

        # Delete the collection
        request, response = await async_client.delete(f'/api/collections/{collection_id}')

        # Check response
        assert response.status_code == HTTPStatus.NO_CONTENT

        # Verify collection is deleted
        assert test_session.query(Collection).filter_by(id=collection_id).count() == 0

    @pytest.mark.asyncio
    async def test_delete_channel_collection_with_videos(
            self, async_client, test_session, test_directory, channel_factory, video_factory
    ):
        """Test that deleting a channel collection with videos orphans the videos."""
        from modules.videos.models import Channel

        # Create a channel with videos
        channel = channel_factory(name='test', directory=test_directory / 'videos' / 'test')
        video = video_factory(channel_id=channel.id)
        test_session.commit()

        collection_id = channel.collection.id
        channel_id = channel.id
        video_path = video.video_path

        # Delete the collection
        request, response = await async_client.delete(f'/api/collections/{collection_id}')

        # Check response
        assert response.status_code == HTTPStatus.NO_CONTENT

        # Verify collection is deleted
        assert test_session.query(Collection).filter_by(id=collection_id).count() == 0

        # Channel should also be deleted (CASCADE from Collection)
        assert test_session.query(Channel).filter_by(id=channel_id).count() == 0

        # Video should still exist but be orphaned (channel_id = NULL)
        assert video.channel_id is None, 'Video should be orphaned when Channel is deleted'
        assert video.video_path == video_path, 'Video path should not change'
        assert video.video_path.is_file(), 'Video file should still exist'


class TestCollectionTagging:
    """Test the POST /api/collections/<id>/tag endpoint for tagging and un-tagging."""

    @pytest.mark.asyncio
    async def test_untag_collection(
            self, async_client, test_session, test_directory, tag_factory
    ):
        """Test that sending tag_name=null removes the tag from a collection."""
        # Create a tag
        tag = await tag_factory('TestTag')
        test_session.flush()

        # Create a domain collection with a tag and directory
        collection = Collection(
            name='example.com',
            kind='domain',
            directory=test_directory / 'archive' / 'TestTag' / 'example.com',
            tag_id=tag.id
        )
        test_session.add(collection)
        test_session.commit()

        # Verify collection has the tag
        assert collection.tag_id == tag.id
        assert collection.tag_name == 'TestTag'

        # Send POST request to un-tag (with tag_name: null)
        request, response = await async_client.post(
            f'/api/collections/{collection.id}/tag',
            json={'tag_name': None}
        )

        # Check response
        assert response.status_code == HTTPStatus.OK

        # Verify the tag has been removed
        assert collection.tag_id is None
        assert collection.tag_name is None

    @pytest.mark.asyncio
    async def test_tag_collection_without_directory(
            self, async_client, test_session, tag_factory
    ):
        """Test that tagging a collection without a directory works."""
        # Create a tag
        tag = await tag_factory('TestTag')
        test_session.flush()

        # Create a domain collection WITHOUT a directory
        collection = Collection(
            name='example.com',
            kind='domain',
            directory=None  # No directory!
        )
        test_session.add(collection)
        test_session.commit()

        # Verify collection has no directory
        assert collection.directory is None

        # Send POST request to tag the collection
        request, response = await async_client.post(
            f'/api/collections/{collection.id}/tag',
            json={'tag_name': 'TestTag'}
        )

        # Check response - should succeed
        assert response.status_code == HTTPStatus.OK

        # Verify the tag was set
        assert collection.tag_id == tag.id
        assert collection.tag_name == 'TestTag'
        # Directory should still be None - not auto-generated
        assert collection.directory is None

    @pytest.mark.asyncio
    async def test_get_tag_info_without_directory(
            self, async_client, test_session
    ):
        """Test that get_tag_info returns None for suggested_directory when collection has no directory."""
        # Create a domain collection WITHOUT a directory
        collection = Collection(
            name='example.com',
            kind='domain',
            directory=None  # No directory!
        )
        test_session.add(collection)
        test_session.commit()

        # Request tag info
        request, response = await async_client.post(
            f'/api/collections/{collection.id}/tag_info',
            json={'tag_name': 'TestTag'}
        )

        # Check response
        assert response.status_code == HTTPStatus.OK
        data = response.json

        # For collections without a directory, suggested_directory should be None
        # (Currently it always computes a directory path)
        assert data['suggested_directory'] is None
        # No conflict checking needed without a directory
        assert data['conflict'] is False
        assert data['conflict_message'] is None


@pytest.mark.asyncio
async def test_get_channel_collections_uses_summary_columns_and_batches_queries(
        async_client, test_session, test_directory, channel_factory, video_factory, tag_factory):
    """Listing channel collections reads the trigger-maintained channel summary columns and
    loads downloads and tags in batches, so the query count does not grow with the channel count.

    A production DB was measured at 143 s cold for this listing: summing FileGroup sizes touched a
    random page of the 2 GB file_group table per video, and each collection lazy-loaded its
    downloads and tag one query at a time.
    """
    from sqlalchemy import event
    from wrolpi.collections import lib
    from wrolpi.downloader import DownloadFrequency

    await tag_factory('one')
    await tag_factory('two')
    channels = []
    for i in range(6):
        tag_name = ('one', 'two', None)[i % 3]
        channel = channel_factory(name=f'Channel {i}', download_frequency=DownloadFrequency.weekly, tag_name=tag_name)
        video_factory(channel_id=channel.id, with_video_file=True)
        video_factory(channel_id=channel.id, with_video_file=True)
        channels.append(channel)
    test_session.commit()
    test_session.expire_all()

    statements = []
    engine = test_session.get_bind()

    def before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, 'before_cursor_execute', before_cursor_execute)
    try:
        collections = lib.get_collections(test_session, kind='channel')
    finally:
        event.remove(engine, 'before_cursor_execute', before_cursor_execute)

    assert len(collections) == 6
    for channel, data in zip(channels, sorted(collections, key=lambda i: i['name'])):
        assert data['channel_id'] == channel.id
        assert data['video_count'] == channel.video_count == 2
        assert data['total_size'] == channel.total_size > 0
        assert data['min_download_frequency'] == DownloadFrequency.weekly
        assert data['tag_name'] == channel.tag_name
        # The listing does not carry Downloads; the detail endpoint does.
        assert 'downloads' not in data
    # BEGIN, collections, min frequencies, channel summaries, tags: fixed count regardless of channel count.
    assert len(statements) <= 5, '\n'.join(statements)
    assert not any('file_group' in s for s in statements), 'Channel sizes must come from channel.total_size'
    # channel and download rows are wide (info_json); the listing must be answered by covering indexes.
    assert not any('info_json' in s for s in statements), 'No channel or download row may be loaded'
    engine_plan = lambda sql: ' '.join(r[3] for r in test_session.execute(sa_text(f'EXPLAIN QUERY PLAN {sql}')))  # noqa
    assert 'COVERING INDEX channel_collection_summary_idx' in engine_plan(
        'SELECT collection_id, id, video_count, total_size FROM channel WHERE collection_id IN (1, 2)')
    assert 'COVERING INDEX download_collection_frequency_idx' in engine_plan(
        'SELECT collection_id, MIN(frequency) FROM download WHERE collection_id IN (1, 2) AND frequency > 0'
        ' GROUP BY collection_id')


@pytest.mark.asyncio
async def test_domain_collection_summary_columns_follow_archives(
        async_client, test_session, test_directory, archive_factory):
    """`collection.item_count` and `collection.total_size` of a Domain Collection are kept current
    by triggers as Archives are added, resized, re-assigned and deleted, and the listing reads
    them without joining file_group."""
    from sqlalchemy import event
    from wrolpi.collections import lib
    from wrolpi.files.models import FileGroup

    archive1 = archive_factory(domain='example.com', title='One', url='https://example.com/1')
    archive2 = archive_factory(domain='example.com', title='Two', url='https://example.com/2')
    archive3 = archive_factory(domain='other.org', title='Three', url='https://other.org/3')
    test_session.commit()

    def summaries() -> dict:
        test_session.expire_all()
        return {c.name: (c.item_count, c.total_size) for c in
                test_session.query(Collection).filter_by(kind='domain')}

    sizes = {i.file_group.id: i.file_group.size for i in (archive1, archive2, archive3)}
    assert all(sizes.values()), 'archives must have a size for this test to mean anything'
    assert summaries() == {
        'example.com': (2, sizes[archive1.file_group.id] + sizes[archive2.file_group.id]),
        'other.org': (1, sizes[archive3.file_group.id]),
    }

    # A FileGroup's size changes (refresh found the files grew).
    test_session.query(FileGroup).filter_by(id=archive1.file_group.id).update({'size': 1_000_000})
    test_session.commit()
    assert summaries()['example.com'] == (2, 1_000_000 + sizes[archive2.file_group.id])

    # An Archive moves to another Domain.
    other = test_session.query(Collection).filter_by(name='other.org').one()
    test_session.execute(
        sa_text('UPDATE archive SET collection_id = :cid WHERE id = :aid'),
        {'cid': other.id, 'aid': archive2.id})
    test_session.commit()
    assert summaries() == {
        'example.com': (1, 1_000_000),
        'other.org': (2, sizes[archive3.file_group.id] + sizes[archive2.file_group.id]),
    }

    # An Archive is deleted.
    test_session.execute(sa_text('DELETE FROM archive WHERE id = :aid'), {'aid': archive1.id})
    test_session.commit()
    assert summaries()['example.com'] == (0, 0)

    # The listing reads the columns: no file_group in any statement.
    statements = []
    engine = test_session.get_bind()
    listener = lambda conn, cursor, statement, *_: statements.append(statement)  # noqa: E731
    event.listen(engine, 'before_cursor_execute', listener)
    try:
        collections = lib.get_collections(test_session, kind='domain')
    finally:
        event.remove(engine, 'before_cursor_execute', listener)
    by_name = {c['name']: c for c in collections}
    assert (by_name['example.com']['archive_count'], by_name['example.com']['size']) == (0, 0)
    assert (by_name['other.org']['archive_count'], by_name['other.org']['size']) == \
           (2, sizes[archive3.file_group.id] + sizes[archive2.file_group.id])
    assert not any('file_group' in s for s in statements), '\n'.join(statements)


@pytest.mark.asyncio
async def test_listing_matches_each_collections_json(async_client, test_session, test_directory, tag_factory):
    """The listing reads columns rather than Collection objects (thousands of authors), so each listed Collection
    must still say what `Collection.__json__` says, for every kind."""
    from wrolpi.collections import lib
    from wrolpi.downloader import Download
    tag = await tag_factory('Shared')
    collections = [
        Collection(name='Channel', kind='channel', directory=test_directory / 'videos/channel', file_format='old'),
        Collection(name='Domain', kind='domain', directory=test_directory / 'archive/domain', tag_id=tag.id),
        Collection(name='Author', kind='author', description='Writes', item_count=3, total_size=30),
        Collection(name='Subject', kind='subject'),
        Collection(name='Managed Playlist', kind='playlist', tag_id=tag.id),
        Collection(name='Custom Playlist', kind='playlist', directory=test_directory / 'my playlist'),
        Collection(name='Elsewhere', kind='author', directory='/somewhere/else'),
    ]
    test_session.add_all(collections)
    test_session.flush()
    test_session.add(Download(url='https://example.com/feed', collection_id=collections[0].id, frequency=3600))
    test_session.commit()

    listed = {i['id']: i for i in lib.get_collections(test_session)}
    ids = [i.id for i in collections]
    loaded = {i.id: i for i in test_session.query(Collection).options(*Collection.json_options())
              .filter(Collection.id.in_(ids))}
    for collection in (loaded[i] for i in ids):
        expected = collection.__json__()
        expected.pop('downloads')
        got = {k: v for k, v in listed[collection.id].items() if k in expected}
        if collection.kind not in ('domain', 'channel'):
            # Generic Collections report their counted items (none here), as before.
            expected['item_count'] = 0
        assert got == expected, collection.name
    assert listed[ids[0]]['min_download_frequency'] == 3600
    assert listed[ids[4]]['directory'].endswith('Shared/Managed Playlist')
    assert listed[ids[6]]['directory'] == '/somewhere/else'
