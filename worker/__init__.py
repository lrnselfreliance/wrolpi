"""The WROLPi Worker: a service that runs heavy jobs (Whisper transcription) for one or more WROLPi.

A WROLPi uploads the input of a job, then asks for the job until it is finished; the Worker never connects to a
WROLPi.  Jobs run one at a time, in the order they arrived.

This package is imported by two Pythons in the Worker's image (see `worker.hardware.Stack`).  Only `worker.main` and
`worker.jobs` may import Sanic; `worker.transcribe` runs under the legacy stack, which has no Sanic.
"""
