"""Opt-in checks of real SQL, ownership, concurrent reservation and recovery."""

from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool
import pytest

from app.business_store import BusinessStore
from app.config import get_settings
from app.video_store import VideoCapacityError, VideoJobStore, setup_video_jobs


def test_video_job_ownership_reservation_and_restart(request):
    if not request.config.getoption('--video-postgres'):
        pytest.skip('Use --video-postgres for isolated PostgreSQL integration')
    uri = BusinessStore(get_settings()).database_uri()
    schema = 'video_test_' + uuid4().hex
    with psycopg.connect(uri, autocommit=True, connect_timeout=5) as admin:
        admin.execute(sql.SQL('CREATE SCHEMA {}').format(sql.Identifier(schema)))
        try:
            with ConnectionPool(uri, min_size=1, max_size=4, kwargs={
                    'row_factory': dict_row, 'options': f'-csearch_path={schema}', 'connect_timeout': 5}) as pool:
                with pool.connection() as conn:
                    setup_video_jobs(conn)
                    setup_video_jobs(conn)  # Schema setup is repeatable.
                    conn.commit()
                store = VideoJobStore()
                store.connection = pool.connection
                scope = dict(user_id='alice', thread_id='chat')
                with ThreadPoolExecutor(max_workers=2) as workers:
                    results = list(workers.map(lambda _: store.reserve(scope, 'i2v', 'http://original:9016'), range(2)))
                assert sum(created for _, created in results) == 1
                task_id = results[0][0]['task_id']
                assert results[1][0]['task_id'] == task_id
                store.update(scope, task_id, status='processing', video_id='video_remote', details={'seed': 42})
                reader = VideoJobStore()  # Simulate a fresh API process.
                reader.connection = pool.connection
                assert reader.get(scope, task_id)['base_url'] == 'http://original:9016'
                assert reader.get(scope, task_id)['video_id'] == 'video_remote'
                assert reader.list(dict(user_id='bob', thread_id='chat')) == []
                with pytest.raises(ValueError):
                    reader.get(dict(user_id='alice', thread_id='different'), task_id)
                with pytest.raises(ValueError):
                    reader.update(dict(user_id='bob', thread_id='chat'), task_id, status='completed')
                store.update(scope, task_id, status='unknown')
                assert reader.reserve(scope, 'i2v', 'http://different:9016')[1] is False
                store.update(scope, task_id, status='completed', delivery={'files': [{'id': task_id}]})
                assert reader.get(scope, task_id)['delivery']['files'][0]['id'] == task_id
                assert reader.reserve(scope, 'i2v', 'http://different:9016')[1] is True
                assert reader.reserve(scope, 's2v', 'http://original:9116')[1] is True

                parallel_scope = dict(user_id='parallel', thread_id='shots')
                urls = tuple(f'http://worker-{i}:9016' for i in range(4))

                def reserve_shot(index):
                    return store.reserve(parallel_scope, 'i2v', urls[0], service_urls=urls, concurrency=4,
                                         request_key=f'S{index}-v1', request_hash=f'input-{index}')

                with ThreadPoolExecutor(max_workers=4) as workers:
                    parallel = list(workers.map(reserve_shot, range(4)))
                assert all(created for _, created in parallel)
                assert {row['base_url'] for row, _ in parallel} == set(urls)
                assert len({row['task_id'] for row, _ in parallel}) == 4
                assert reserve_shot(0)[1] is False
                with pytest.raises(VideoCapacityError) as full:
                    reserve_shot(4)
                assert set(full.value.task_ids) == {row['task_id'] for row, _ in parallel}
                with pytest.raises(ValueError, match='request_key'):
                    store.reserve(parallel_scope, 'i2v', urls[0], concurrency=4,
                                  request_key='S0-v1', request_hash='changed')
                store.update(parallel_scope, parallel[0][0]['task_id'], status='completed')
                assert reserve_shot(0)[1] is False
                next_row, created = reserve_shot(4)
                assert created and next_row['base_url'] == parallel[0][0]['base_url']

                duplicate_scope = dict(user_id='parallel', thread_id='replay')
                with ThreadPoolExecutor(max_workers=4) as workers:
                    replays = list(workers.map(lambda _: store.reserve(
                        duplicate_scope, 'i2v', urls[0], concurrency=4,
                        request_key='S1-v1', request_hash='same-input'), range(4)))
                assert sum(created for _, created in replays) == 1
                assert len({row['task_id'] for row, _ in replays}) == 1
        finally:
            admin.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(sql.Identifier(schema)))
