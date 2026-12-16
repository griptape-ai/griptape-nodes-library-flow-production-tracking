"""The run setting's words for this library: the kit's ShotGrid labels, with the tracker named as Flow Production
Tracking in messages. The API words (dry run, execute, batch) stay the same."""

from dataclasses import replace

from flow_tracking._kit.run import SHOTGRID_LABELS

LABELS = replace(SHOTGRID_LABELS, tracker="Flow Production Tracking")
