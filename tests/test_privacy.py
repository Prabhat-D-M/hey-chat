import unittest
from privacy.monitor import Graph, device


class Privacy(unittest.TestCase):
    def test_devices(self):
        self.assertEqual(device("/dev/video0"), "camera")
        self.assertEqual(device("/dev/video12"), "camera")
        self.assertEqual(device("/dev/snd/pcmC1D4c"), "microphone")
        self.assertIsNone(device("/dev/snd/pcmC1D4p"))
        self.assertIsNone(device("/dev/snd/controlC0"))

    def test_event_sources(self):
        graph = Graph()
        def node(id, source, role=None):
            return {"id": id, "type": "PipeWire:Interface:Node", "info": {
                "state": "running", "props": {"media.class": source, "media.role": role}}}
        self.assertEqual(graph.update([node(5, "Audio/Sink"), node(6, "Video/Source", "Screen")]), set())
        self.assertEqual(graph.update([node(7, "Audio/Source")]), {"microphone"})
        self.assertEqual(graph.update([node(8, "Video/Source")]), {"microphone", "camera"})
        self.assertEqual(graph.update([{"id": 8, "info": {"state": "suspended"}}]), {"microphone"})
        self.assertEqual(graph.update([{"id": 7, "info": None}]), set())
