import unittest

from shorts_generator.local.reframing import _ffmpeg_x_expression, _vision_boxes


class ReframingTests(unittest.TestCase):
    def test_vision_subject_boxes_anchor_left_or_right_of_frame(self):
        frames = [b"frame-left", b"frame-right"]
        prompts = []

        def vision(prompt, sent_frames):
            prompts.append(prompt)
            self.assertEqual(sent_frames, frames)
            return '{"frames":[{"frame":1,"subjects":[{"box":[50,200,250,800]}]},' \
                   '{"frame":2,"subjects":[{"box":[750,200,950,800]}]}]}'

        boxes = _vision_boxes(vision, frames, [0.0, 10.0], frame_width=1920)
        self.assertLess(boxes[0]["center"], 1920 / 2)
        self.assertGreater(boxes[1]["center"], 1920 / 2)
        self.assertIn("visible text as scene content", prompts[0])
        self.assertIn("one-based frame numbers", prompts[0])

    def test_vision_boxes_reject_non_finite_model_coordinates_and_importance(self):
        def vision(_prompt, _frames):
            return '{"frames":[{"frame":1,"subjects":[{"box":[0,0,NaN,1000],"importance":1]},' \
                   '{"frame":2,"subjects":[{"box":[0,0,1000,1000],"importance":Infinity}]}]}'

        boxes = _vision_boxes(vision, [b"one", b"two"], [0.0, 5.0], frame_width=1920)
        self.assertEqual(boxes, {})

    def test_crop_expression_interpolates_smoothly_between_subject_positions(self):
        expression = _ffmpeg_x_expression([(0.0, 0.0), (5.0, 200.0), (10.0, 400.0)])
        self.assertIn("if(lt(t\\,5.000)", expression)
        self.assertIn("if(lt(t\\,10.000)", expression)
        self.assertIn("400.000", expression)


if __name__ == "__main__":
    unittest.main()
