"""The Worker's queue of jobs.

Jobs are kept in memory and run one at a time, in the order they arrived: one GPU cannot hold two models.  A job's
id is the hash of its input, so a WROLPi that asks for the same work again (it restarted, or lost the connection)
gets the job it already started, or its finished result, rather than a second run.
"""
import asyncio
import hashlib
import json
import logging
import pathlib
import shutil
import time
from collections import OrderedDict
from typing import Awaitable, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

QUEUED, RUNNING, DONE, FAILED, CANCELLED = 'queued', 'running', 'done', 'failed', 'cancelled'
FINISHED = {DONE, FAILED, CANCELLED}
# How long a finished job is kept for the WROLPi that asked for it.
RESULT_TTL = 24 * 60 * 60
# How long cancelling waits for the running job's process to stop.
CANCEL_TIMEOUT = 10


class Job:

    def __init__(self, id_: str, kind: str, params: dict, directory: pathlib.Path):
        self.id = id_
        self.kind = kind
        self.params = params
        # The job's input, deleted when the job finishes.
        self.directory = directory
        self.status = QUEUED
        self.progress: Optional[float] = None
        self.error: Optional[str] = None
        self.result = None
        self.created = time.time()
        self.finished: Optional[float] = None

    @property
    def is_finished(self) -> bool:
        return self.status in FINISHED

    def __json__(self) -> dict:
        return dict(id=self.id, kind=self.kind, params=self.params, status=self.status, progress=self.progress,
                    error=self.error, result=self.result, created=self.created, finished=self.finished)


# Runs a job; returns its result.  Reports progress (a percent) through the callable.
Runner = Callable[[Job, Callable[[float], None]], Awaitable[object]]


def job_id(kind: str, params: dict, data: bytes) -> str:
    digest = hashlib.sha256()
    digest.update(json.dumps([kind, params], sort_keys=True).encode())
    digest.update(data)
    return digest.hexdigest()


class JobQueue:

    def __init__(self, directory: pathlib.Path, runners: Dict[str, Runner]):
        self.directory = directory
        self.runners = runners
        self.jobs: 'OrderedDict[str, Job]' = OrderedDict()
        self.changed: Optional[asyncio.Condition] = None
        self.running: Optional[Job] = None
        self._task: Optional[asyncio.Task] = None
        # The running job, once it was asked to be cancelled.
        self._cancelled: Optional[Job] = None

    def _condition(self) -> asyncio.Condition:
        # Created on first use: the queue is made before the event loop is running.
        if self.changed is None:
            self.changed = asyncio.Condition()
        return self.changed

    async def _notify(self):
        async with self._condition():
            self._condition().notify_all()

    @property
    def queued(self) -> List[Job]:
        return [i for i in self.jobs.values() if i.status == QUEUED]

    def position(self, job: Job) -> Optional[int]:
        """How many jobs run before this one starts; None when it is not waiting."""
        if job.status != QUEUED:
            return None
        return self.queued.index(job) + (1 if self.running else 0)

    def describe(self, job: Job) -> dict:
        return dict(job.__json__(), position=self.position(job))

    def prune(self):
        """Forget jobs that finished long ago."""
        oldest = time.time() - RESULT_TTL
        for id_ in [k for k, v in self.jobs.items() if v.is_finished and v.finished < oldest]:
            del self.jobs[id_]

    async def submit(self, kind: str, params: dict, data: bytes = b'', name: str = 'input') -> Job:
        """Queue a job, unless the same job is waiting, running, or done."""
        if kind not in self.runners:
            raise ValueError(f'Unknown kind of job: {kind}')
        self.prune()
        id_ = job_id(kind, params, data)
        job = self.jobs.get(id_)
        if job and job.status not in (FAILED, CANCELLED):
            return job
        # A job that failed or was cancelled is run again, at the back of the queue.
        self.jobs.pop(id_, None)
        directory = self.directory / id_
        directory.mkdir(parents=True, exist_ok=True)
        if data:
            (directory / name).write_bytes(data)
        job = self.jobs[id_] = Job(id_, kind, params, directory)
        logger.info(f'Queued {kind} job {id_[:12]}')
        await self._notify()
        return job

    def get(self, id_: str) -> Optional[Job]:
        return self.jobs.get(id_)

    async def wait(self, job: Job, timeout: float):
        """Return when `job` is finished, or after `timeout` seconds."""
        try:
            async with self._condition():
                await asyncio.wait_for(self._condition().wait_for(lambda: job.is_finished), timeout)
        except asyncio.TimeoutError:
            pass

    async def _finish(self, job: Job, status: str, result=None, error: str = None):
        job.status, job.result, job.error, job.finished = status, result, error, time.time()
        shutil.rmtree(job.directory, ignore_errors=True)
        await self._notify()

    async def cancel(self, job: Job):
        if job.is_finished:
            return
        if job is self.running and self._task:
            # The runner stops its process; `run_next` marks the job cancelled.
            self._cancelled = job
            self._task.cancel()
            # So the caller is told the job is cancelled, not that it is still running.
            await self.wait(job, CANCEL_TIMEOUT)
        else:
            await self._finish(job, CANCELLED)

    async def run_next(self) -> Optional[Job]:
        """Run the job that has waited longest.  None when no job is waiting."""
        job = next(iter(self.queued), None)
        if not job:
            return None
        self.running = job
        job.status = RUNNING
        await self._notify()

        def set_progress(percent: float):
            job.progress = percent

        self._task = asyncio.ensure_future(self.runners[job.kind](job, set_progress))
        try:
            result = await self._task
        except asyncio.CancelledError:
            if self._cancelled is not job:
                # The queue was cancelled (the service is stopping), not the job.
                self._task.cancel()
                raise
            logger.info(f'Cancelled {job.kind} job {job.id[:12]}')
            await self._finish(job, CANCELLED)
        except Exception as e:
            logger.error(f'{job.kind} job {job.id[:12]} failed', exc_info=e)
            await self._finish(job, FAILED, error=str(e))
        else:
            job.progress = 100
            await self._finish(job, DONE, result=result)
        finally:
            self.running = self._task = self._cancelled = None
        return job

    async def run_forever(self):
        while True:
            if not await self.run_next():
                async with self._condition():
                    await self._condition().wait_for(lambda: bool(self.queued))
