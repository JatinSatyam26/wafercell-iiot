# Wafer images, edge AI and the delivery check

Back to the [README](../README.md).

## Wafer images and edge AI

Each wafer is photographed at the moment the PLC has it under the inspection camera, and the picture is kept
as evidence next to the verdict.

1. **Trigger:** the PLC step reaches 7 (inspection), or 8 or 9 if step 7 was shorter than a poll. That happens once per wafer.
2. **Capture:** an HTTP GET of the camera's `/snapshot.jpg`, from the cell's own vision service on the laptop. Nothing is sent to the PLC.
3. **Store:** the JPEG is kept on disk and hashed (SHA-256), so the cloud copy can be checked byte for byte.
4. **Edge AI:** the tape classifier trained on Isaac Sim images only (ResNet-18, ONNX,
   [`wafercell/tape_model.py`](../wafercell/tape_model.py)) classifies the frame on the edge PC. Its label and
   confidence are recorded next to the PLC's verdict, which comes from the cell's own colour check.
5. **Event:** an `image` event (cycle, wafer, hash, size, model answer) travels through the same outbox, MQTT/TLS and IoT Hub as every other event.
6. **Upload:** the JPEG goes to a private Azure Blob container through **Azure IoT Hub file upload**. The hub gives
   the device a one-hour upload link for its linked storage, so the edge holds no storage credential. Uploads are
   queued in SQLite and retried.
7. **Cloud:** `cell.wafer_images` lines up each image, the PLC verdict and the AI answer. `agree` and
   `needs_review` (the AI disagrees or is below 0.80 confidence) say which wafers a person should look at. The
   AI assistant's `show_wafer_image` tool returns the picture after checking its SHA-256 against the edge's hash.

```powershell
& $py -m pip install -r requirements-vision.txt
& $py edge\edge_node.py --plc-host 192.168.10.10 --plc-port 502 --broker azure `
      --camera-url http://127.0.0.1:8080/snapshot.jpg --image-model <tape_cls.onnx>
```

Without the bench, [`tools/stand_in_camera.py`](../tools/stand_in_camera.py) serves **synthetic** frames (each one says so on the image)
of the simulated wafer, so the whole path can be run end to end (`demo\run_live_demo.ps1` starts it). Tested on
2026-12-03: simulated cycle → images captured at step 7 → edge AI → IoT Hub upload → Blob → Neon → the assistant
returned the image, with the hash verified. Synthetic frames prove the pipeline, not the model.

On **real** bench images (2026-12-03, 20 frames) the model was right 20 / 20 times, and the cell's own colour check
17 / 20. The model's answer does not depend on the ROI box drawn on the frames. Every frame's Azure copy matched the
edge's hash. Details, limits and a threshold recommendation for the colour check are in
[`docs/REAL_IMAGE_ACCURACY.md`](REAL_IMAGE_ACCURACY.md). The ONNX model file (45 MB) is not in this repository.

## Delivery check (silent sort failures)

The PLC counts a wafer as sorted when the Pro 600 reports its job done. Nothing in the program checks that the
wafer reached the rack, and on 2026-12-03 three wafers did not: each caught on the carrier's curved edge and fell
back into it, and the PLC still logged the cycle OK. The edge now checks every sort with sensors it already reads
([`wafercell/derive.py`](../wafercell/derive.py)) and sends one `delivery` event:

| Result | When |
|---|---|
| `delivered` | a sensor of the target rack (blue for a pass, black for a reject) switched on during the sort |
| `not_confirmed` | none did within 3 s after the sort ended: a silent failure |
| `cant_verify` | every level of the target rack was already occupied, a fault interrupted the sort, or the PLC was lost |

`fell_back` (the carrier sensor saw the wafer again after the pick) is recorded as evidence only: on 2026-12-03 one
wafer caught for 2.8 s and was still delivered. The carrier sensor cannot decide on its own, because it also reads
empty once the carrier drives away.

`cell.deliveries` lists the results and the assistant's `deliveries` tool answers *"Which sorts were not confirmed?"*.
Checked three ways:
- **Replay of the real polls of 2026-12-03:** it matches the operator on every sort they reported, and it reproduces
  the run's 115 stored cycle, wafer, inspection and fault events exactly.
- **Live on the simulator** (`sim/fake_plc.py --drop 1.2 --drop 2.2`), through Azure IoT Hub, Neon and the assistant.
  This also covers two wafers sorted to the same rack, a case the bench did not produce that day.
- **Unit tests** for a full rack, a fault during the sort, and a lost PLC.

The live edge did not have the check on 2026-12-03, so those 17 results were derived afterwards from the raw log with
[`tools/backfill_deliveries.py`](../tools/backfill_deliveries.py) and are labelled `derived` in the database.
