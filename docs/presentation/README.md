# Presentation files

| File | What it is |
|---|---|
| [`final_presentation.pdf`](final_presentation.pdf) | The 13 slides presented on 2026-12-02 |
| [`final_presentation.pptx`](final_presentation.pptx) | The same deck with speaker notes and the demo video on slide 9 |
| [`demo_video.mp4`](demo_video.mp4) | The demo on its own: 2 min 11 s, recorded 2026-12-01, narrated by a computer voice, waiting time cut. The cycles come from the cell's own simulator, so no robot moves. The question about cycle c0007 is about a real bench-3 cycle |
| [`proposal_2026-10-14.pdf`](proposal_2026-10-14.pdf) | The project proposal. It shows the plan at that time |

The proposal planned an EMQX broker, MQTT v5 and an Ignition gateway. The finished system uses Azure IoT Hub, MQTT 3.1.1 and a
Python edge program instead. The main [README](../../README.md) describes what was built.

**Credit, corrected after the presentation.** The slides and the proposal credit the cell to "Alonso Preciado Martinez and the cell
team". The cell team is two people, Alonso Preciado Martinez and Jatin Satyam. The PLC program and the robot bridges are Alonso's
work. The rest of the cell (hardware setup, vision bridge, simulator and operator HMI) was built by both of them together.
