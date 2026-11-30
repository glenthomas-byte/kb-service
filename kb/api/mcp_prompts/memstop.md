---
name: memstop
title: Stop memory sync
description: Stop a running memsync; it finishes the task in hand and stops.
version: 1.0.0
---
Call the memory's `sync` tool with action `stop`.

Then tell the user in one line: either that the running memsync will stop after the task in hand (it then reports
what it did), or, if the reply says no sync is running, that there was nothing to stop.
