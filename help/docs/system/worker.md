# Worker: Heavy Jobs on a Faster Computer

A **Worker** does heavy jobs for one or more WROLPi. Its first job is generating a video's captions with
[Whisper](https://github.com/openai/whisper), which is far too slow for a Raspberry Pi. The Worker runs on a faster
computer, ideally one with an NVIDIA graphics card (GPU), and every WROLPi on your network can share it.

Your WROLPi does the light part itself: it extracts the video's audio (a few megabytes), sends that to the Worker,
waits, and writes the captions the Worker returns beside the video. The video never leaves your WROLPi.

A Worker is optional. Without one, WROLPi works as before, and the captioning features described here are hidden
or refused.

## Before You Start

| Requirement | Why |
|---|---|
| A computer running **WROLPi in Docker** | The Worker is one of the Docker containers. A Raspberry Pi or Debian WROLPi uses a Worker, it does not run one. |
| About 10 GB of free disk space, and the Internet the first time | The Worker's container is large, and it downloads the Whisper models you choose. |
| For a GPU: NVIDIA's driver and the **NVIDIA Container Toolkit** on that computer | Docker needs both to give the container the GPU. Without them the Worker uses the CPU. |
| Each WROLPi can reach the Worker on port **8090** | A WROLPi always connects to the Worker, never the other way. |

## Start the Worker

The Worker is off until you turn it on.

> On the computer that runs WROLPi in Docker, build the containers. To use an NVIDIA GPU, start the containers
> with the GPU file added:
>
> `docker compose -f docker-compose.yml -f docker-compose.gpu.yml up -d`
>
> Without a GPU, start them as usual (`docker compose up -d`).

> Open that WROLPi's [Controller](../controller/index.md) page, find **worker** in the Services list, and click
> its **Start** button (the green one).

![The worker in the Controller's Services list, with its Start button](worker-controller-start.png)

The Worker stays on after a restart of the containers, until you click **Stop**.

## Use the Worker from a WROLPi

> On each WROLPi that should use the Worker, click **Admin**, then **Settings**. In the **Worker** section, enter
> the Worker's address, for example `http://192.168.0.10:8090`, and click **Save**.

![The Worker section of Settings: the Worker URL, its state, and the Whisper models](worker-settings.png)

The section then shows the Worker's state:

| Shown | Meaning |
|---|---|
| **Ready**, "Transcribes with: (your graphics card)" | The Worker is using the GPU. |
| **Ready**, "Transcribes with: CPU (slow)" | The Worker found no GPU it can use. A message says why. |
| **Starting** | The Worker is testing its GPU; this takes up to a minute after it starts. |
| **Unreachable** | The address is wrong, the Worker is stopped, or the network blocks port 8090. |
| "Idle", or "1 running, 3 waiting" | The Worker's jobs, from every WROLPi that uses it. |

### Download a Whisper Model

A Worker cannot transcribe until it has a model.

> In the **Worker** section, click **Download** beside the model marked "(recommended)".

The Worker downloads the model from the Internet and keeps it; this is needed once. The models are:

| Model | Use it when |
|---|---|
| large-v3-turbo | The Worker has a GPU with 5 GB of memory or more. The most accurate at a good speed; recommended there. |
| small | The Worker has a smaller GPU, or only a CPU; recommended there. |
| tiny, base | You want speed over accuracy. |
| medium, large-v3 | You want to try them; they are slower than large-v3-turbo. |

A job uses the recommended model.

## Generate Captions for a Video

> Open the video, click **Edit**, then **Generate Captions...**. Leave **Language** empty to have it detected, or
> enter a code such as `en`, `es` or `de`, and click **Generate**.

![The Edit menu of a video, with Generate Captions](../modules/videos/video-edit-menu.png)

The window shows the job's progress, and your place in the Worker's queue. You can close it; the job continues, and
you are notified when it finishes. The captions then appear in the video's **Captions** tab, and what is said in
the video can be [searched](../modules/videos/index.md#searching).

The menu item is only shown when a Worker is set in Settings. A video that already has captions is refused:
captions are never replaced.

## Generate Captions for Downloads

Videos can be captioned as they are downloaded. Two settings control this; see
[Generating Missing Captions](../modules/videos/index.md#generating-missing-captions).

## How Fast Is It?

It depends on the Worker's hardware, and on the model. As a guide, with the model recommended for each:

| Worker | Model | A one hour video takes about |
|---|---|---|
| An older gaming GPU (GTX 980 Ti) | large-v3-turbo | 7 minutes |
| A desktop CPU with 8 threads | small | 12 to 35 minutes, depending on its age |

A CPU is much slower with the large models: large-v3-turbo takes longer than the video itself.

## Which Graphics Cards Work?

| Graphics card | Used? |
|---|---|
| NVIDIA RTX 20 series, GTX 16 series, and newer | Yes |
| NVIDIA GTX 900 and GTX 10 series, GTX 750 Ti | Yes, on 64-bit Intel/AMD computers |
| Older NVIDIA cards (GTX 600 and 700 series, and before) | No: the CPU is used |
| AMD and Intel graphics | No: the CPU is used |

The Worker tests the card when it starts, by transcribing a second of silence. If the test fails it uses the CPU,
and the **Worker** section in Settings says why (for example, a driver that is too old).

## Several WROLPi, One Worker

The Worker runs one job at a time. When several WROLPi send jobs, they **take turns**: the next job is the oldest
job of the WROLPi that has waited longest, so one WROLPi downloading a whole channel does not hold up another
WROLPi's single video.

If the Worker restarts, the jobs it held are lost; each WROLPi notices and sends its job again by itself. A WROLPi
that cannot reach the Worker keeps trying for 15 minutes before it gives up on a job.

## Which Captions Were Generated?

WROLPi records which captions it generated, so you can tell them from captions that were downloaded:

* The video's page shows "Generated by WROLPi" beside the caption file, in the video's file list.
* The caption file starts with a comment: `NOTE Generated by WROLPi with Whisper (model ..., language ...)`. Video
  players ignore it.
* The video's `.info.json` file records it in its `wrolpi` section, as `generated_captions`.

Generated captions are not perfect: names and unusual words are often misspelled.

## WROL Mode

While WROL Mode is enabled, captions cannot be generated and models cannot be downloaded.

## Privacy

The audio of a video is sent to your Worker, on your network. Nothing is sent to the Internet: Whisper runs on the
Worker itself. The Worker only uses the Internet when you click **Download** for a model.
