"""DL350 USB/VISA primitives. Commands: IM DL350-17EN, 7th edition."""

import argparse
import json
import math
from contextlib import suppress
from io import BytesIO
import re
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

import pyvisa
from pyvisa.constants import StatusCode
from pyvisa.errors import VisaIOError


def discover_usb():
    manager = pyvisa.ResourceManager()
    try:
        return list(manager.list_resources('USB?*'))
    finally:
        manager.close()


def value(response):
    response = response.strip()
    return response.split(None, 1)[1] if response.startswith(":") else response


def seconds_value(response):
    match = re.fullmatch(r"([+\-\d.eE]+)\s*(ns|us|ms|s)?", response, re.IGNORECASE)
    if not match:
        raise ValueError(f"Invalid interval readback: {response}")
    return float(match[1]) * {None: 1, "s": 1, "ms": 1e-3, "us": 1e-6, "ns": 1e-9}[match[2].lower() if match[2] else None]


class InstrumentError(RuntimeError):
    pass


class VisaCommunicationError(ConnectionError):
    def __init__(self, operation, error):
        message = f'{operation}：{error}'
        if error.error_code == StatusCode.error_not_cic:
            message += '。请确认 DL-Term 等软件已断开此仪器，再重新连接 USB VISA 会话'
        super().__init__(message)


class Recorder:
    def __init__(self, address, manager=None):
        if not address.startswith("USB"):
            raise ValueError("An explicit USB VISA address is required")
        try:
            self.rm = manager if manager is not None else pyvisa.ResourceManager()
        except VisaIOError as error:
            raise VisaCommunicationError('初始化 VISA 资源管理器', error) from error
        self.instrument = None
        operation = f'打开 USB VISA 地址 {address}'
        try:
            self.instrument = self.rm.open_resource(address, open_timeout=5000)
            operation = f'配置 USB VISA 会话 {address}'
            self.instrument.timeout = 10000
            self.instrument.read_termination = "\n"
            self.instrument.write_termination = "\n"
            self.identity = self.query('*IDN?')
            fields = self.identity.split(",")
            if len(fields) < 3 or fields[1].strip().upper() != "DL350":
                raise RuntimeError(f"Target is not DL350: {self.identity}")
            self.address = address
        except Exception as error:
            with suppress(Exception):
                self.close()
            if isinstance(error, VisaIOError):
                raise VisaCommunicationError(operation, error) from error
            raise

    def close(self):
        try:
            if self.instrument is not None:
                self.instrument.close()
        finally:
            self.rm.close()

    def query(self, command):
        try:
            return value(self.instrument.query(command))
        except VisaIOError as error:
            raise VisaCommunicationError(f'查询 {command}', error) from error

    def read_error(self):
        response = self.query(':STATUS:ERROR?')
        return response if int(response.split(',', 1)[0]) else None

    def check_error(self, command=None):
        error = self.read_error()
        if error is not None:
            context = f'执行 {command} 后' if command else '读取仪器错误队列时'
            raise InstrumentError(f'{context}收到仪器错误 {error}')

    def query_checked(self, command):
        response = self.query(command)
        self.check_error(command)
        return response

    def write(self, command):
        try:
            self.instrument.write(command)
        except VisaIOError as error:
            raise VisaCommunicationError(f'发送 {command}', error) from error
        self.check_error(command)

    def condition(self):
        return int(self.query(":STATUS:CONDITION?"))

    def require_idle(self):
        # IM DL350-17EN 5-5: CAP=0, REC=1, TRG=2, RUN=12.
        if self.condition() & 0x1007:
            raise RuntimeError("Acquisition is active; stop explicitly before changing settings or exporting")

    def status(self):
        return {"identity": self.identity, "address": self.address, "condition": self.condition(),
                "acquire": self.query(":ACQUIRE?"), "trigger": self.query(":TRIGGER?")}

    def configure_recorder(self, sample_rate_hz, duration_s):
        if not math.isfinite(sample_rate_hz) or not 5 <= sample_rate_hz <= 100000000:
            raise ValueError("Sample rate must be finite and within 5 to 100000000 Hz; module limits also apply")
        if isinstance(duration_s, bool) or not isinstance(duration_s, int) or not 10 <= duration_s <= 1728000:
            raise ValueError("Memory recorder duration must be an integer from 10 to 1728000 seconds")
        self.require_idle()
        self.check_error()
        days, remainder = divmod(duration_s, 86400)
        hours, remainder = divmod(remainder, 3600)
        minutes, seconds = divmod(remainder, 60)
        for command in (":ACQUIRE:SMODE RECORDER", ":ACQUIRE:RTOUT:MODE OFF", ":ACQUIRE:RECORDER:CONDITION START",
                        f":ACQUIRE:RECORDER:SINTERVAL {1 / sample_rate_hz:.12g}", f":ACQUIRE:RECORDER:TIME {days},{hours},{minutes},{seconds}"):
            self.write(command)
        mode = self.query(":ACQUIRE:SMODE?").upper()
        interval = seconds_value(self.query(":ACQUIRE:RECORDER:SINTERVAL?"))
        actual_time = [int(x) for x in self.query(":ACQUIRE:RECORDER:TIME?").split(",")]
        if mode not in ("REC", "RECORDER") or self.query(":ACQUIRE:RTOUT:MODE?").upper() != "OFF" or self.query(":ACQUIRE:RECORDER:CONDITION?").upper() not in ("STAR", "START"):
            raise RuntimeError("Recorder mode readback mismatch; configuration may be partially applied")
        if not math.isclose(interval, 1 / sample_rate_hz, rel_tol=1e-6) or actual_time != [days, hours, minutes, seconds]:
            raise RuntimeError("Sample interval or duration readback mismatch; configuration may be partially applied")
        return {"sample_rate_hz": 1 / interval, "duration_s": duration_s, "status": self.status()}

    def start(self):
        self.require_idle()
        self.check_error()
        self.write(":START")
        return {"start_command_accepted": True, "condition": self.condition()}

    def update_recording_duration(self, sample_rate_hz, duration_s):
        if not math.isfinite(sample_rate_hz) or not 5 <= sample_rate_hz <= 100000000:
            raise ValueError("Invalid expected sample rate")
        if isinstance(duration_s, bool) or not isinstance(duration_s, int) or not 10 <= duration_s <= 1728000:
            raise ValueError("Memory recorder duration must be an integer from 10 to 1728000 seconds")
        self.require_idle()
        self.check_error()
        days, remainder = divmod(duration_s, 86400)
        hours, remainder = divmod(remainder, 3600)
        minutes, seconds = divmod(remainder, 60)
        self.write(f":ACQUIRE:RECORDER:TIME {days},{hours},{minutes},{seconds}")
        actual_time = [int(x) for x in self.query(":ACQUIRE:RECORDER:TIME?").split(",")]
        interval = seconds_value(self.query(":ACQUIRE:RECORDER:SINTERVAL?"))
        if actual_time != [days,hours,minutes,seconds] or not math.isclose(interval, 1/sample_rate_hz, rel_tol=1e-6):
            raise RuntimeError("修改时长后采样间隔或时长不符；未自动修正或开始采集")
        self.check_error()
        return {"sample_rate_hz":1/interval, "duration_s":duration_s}

    def stop(self):
        self.write(":STOP")
        return self.wait_idle(10)

    def wait_idle(self, timeout_s):
        if not math.isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError("Timeout must be positive and finite")
        deadline = time.monotonic() + timeout_s
        while self.condition() & 0x1007:
            if time.monotonic() >= deadline:
                raise TimeoutError("Acquisition still active; no automatic restart or stop was issued")
            time.sleep(0.2)
        return {"idle": True}

    def download(self, trace, chunk_points=50000, cancelled=None):
        # IM DL350-17EN 4-171: V = Range * signed WORD * 10 / 24000 + Offset.
        import numpy as np
        if not re.fullmatch(r"[1-4],[12]", trace):
            raise ValueError("Voltage download requires a verified 720254 subchannel")
        if isinstance(chunk_points, bool) or not isinstance(chunk_points, int) or chunk_points <= 0:
            raise ValueError("Chunk size must be a positive integer")
        self.require_idle()
        self.check_error()
        c, s = trace.split(",")
        if self.query(f":CHANNEL{c}:VOLTAGE:SCHANNEL{s}:LSCALE:MODE?").upper() != "OFF":
            raise RuntimeError("Linear scaling is enabled; cannot label instrument output as volts")
        timeout = self.instrument.timeout
        previous_format = self.query(":WAVEFORM:FORMAT?")
        previous_order = self.query(":WAVEFORM:BYTEORDER?")
        try:
            self.instrument.timeout = 30000
            for command in (f":WAVEFORM:TRACE {trace}", ":WAVEFORM:RECORD 0",
                            ":WAVEFORM:DATASELECT ACQDATA", ":WAVEFORM:FORMAT WORD", ":WAVEFORM:BYTEORDER LSBFIRST"):
                self.write(command)
            if self.query(":WAVEFORM:FORMAT?").upper() != "WORD" or self.query(":WAVEFORM:BYTEORDER?").upper() not in ("LSBF", "LSBFIRST"):
                raise RuntimeError("Instrument did not accept WORD little-endian waveform format")
            metadata = {name.lower(): self.query(f":WAVEFORM:{name}?")
                        for name in ("MODULE", "BITS", "SIGN", "LENGTH", "SRATE", "RANGE", "OFFSET", "TRIGGER", "TYPE")}
            if metadata["module"].upper() != "M720254" or metadata["type"].upper() not in ("NORM", "NORMAL"):
                raise ValueError("Voltage download supports 720254 NORMAL waveforms only")
            if int(metadata["bits"]) != 16 or int(metadata["sign"]) != 1:
                raise ValueError("Voltage download requires signed 16-bit WORD data")
            range_v, offset_v, rate = (float(metadata[name]) for name in ("range", "offset", "srate"))
            if not all(math.isfinite(v) for v in (range_v, offset_v, rate)) or range_v <= 0 or rate <= 0:
                raise ValueError("Invalid waveform range, offset or sample rate")
            length = int(metadata["length"])
            if length <= 0:
                raise RuntimeError("No acquired waveform data")
            voltages = np.empty(length, dtype=np.float64)
            for start in range(0, length, chunk_points):
                if cancelled is not None and cancelled():
                    raise RuntimeError("电压下载已取消，未生成完整结果文件")
                end = min(start + chunk_points, length) - 1
                self.write(f":WAVEFORM:START {start}")
                self.write(f":WAVEFORM:END {end}")
                response = self.instrument.query_binary_values(":WAVEFORM:SEND?", datatype="B", container=bytes)
                self.check_error()
                if len(response) != (end - start + 1) * 2:
                    raise RuntimeError("WORD waveform block length mismatch")
                values = np.frombuffer(response, dtype="<i2").astype(np.float64)
                values *= range_v / 2400.0
                values += offset_v
                if not np.isfinite(values).all():
                    raise ValueError("Non-finite converted waveform voltage")
                voltages[start:end + 1] = values
            self.require_idle()
            self.check_error()
            return {**metadata, "trace": trace, "complete": True, "points_written": len(voltages),
                    "voltage_values": voltages, "units": "V", "source": "instrument_word_scaled",
                    "conversion_formula": "V = Range * signed_word * 10 / 24000 + Offset"}
        finally:
            self.instrument.timeout = timeout
            original_error = sys.exc_info()[1]
            restore_errors = []
            for command in (f":WAVEFORM:FORMAT {previous_format}", f":WAVEFORM:BYTEORDER {previous_order}"):
                try:
                    self.write(command)
                except Exception as error:
                    restore_errors.append(str(error))
            if restore_errors:
                message = "Waveform settings restoration failed: " + "; ".join(restore_errors)
                if original_error is not None:
                    raise RuntimeError(f"{original_error}; {message}") from original_error
                raise RuntimeError(message)

    def screenshot(self):
        self.require_idle()
        self.check_error()
        previous = {name: self.query(f":IMAGE:{name}?") for name in ("FORMAT", "BACKGROUND", "TONE")}
        timeout = self.instrument.timeout
        try:
            self.instrument.timeout = 30000
            for command in (":IMAGE:FORMAT PNG", ":IMAGE:BACKGROUND NORMAL", ":IMAGE:TONE COLOR"):
                self.write(command)
            data = self.instrument.query_binary_values(":IMAGE:SEND?", datatype="B", container=bytes)
            self.check_error()
            from PIL import Image
            with Image.open(BytesIO(data)) as screen:
                if screen.format != "PNG":
                    raise RuntimeError("仪器返回的截图不是PNG")
                screen.verify()
            return data
        finally:
            self.instrument.timeout = timeout
            for name, setting in previous.items():
                self.write(f":IMAGE:{name} {setting}")

    def export(self, trace, output, chunk_points=50000):
        if not re.fullmatch(r"[1-4](,[1-9][0-9]?)?", trace) or ("," in trace and int(trace.split(",")[1]) > 60):
            raise ValueError("Use a verified analog trace: 1..4 or channel,subchannel (1..60)")
        self.require_idle()
        self.check_error()
        output = Path(output) if output is not None else None
        if output is not None:
            output.mkdir(parents=True, exist_ok=False)
        manifest = {"complete": False, "identity": self.identity, "address": self.address, "trace": trace,
                    "created_utc": datetime.now(timezone.utc).isoformat(), "encoding": "signed int16 little endian",
                    "units": "raw ADC codes; module-specific conversion required", "points_written": 0}
        manifest_path = output / "metadata.json" if output is not None else None
        payload = None
        try:
            for command in (f":WAVEFORM:TRACE {trace}", ":WAVEFORM:RECORD 0", ":WAVEFORM:DATASELECT ACQDATA", ":WAVEFORM:FORMAT WORD", ":WAVEFORM:BYTEORDER LSBFIRST"):
                self.write(command)
            for name in ("MODULE", "BITS", "SIGN", "LENGTH", "SRATE", "RANGE", "OFFSET", "TRIGGER", "TYPE"):
                manifest[name.lower()] = self.query(f":WAVEFORM:{name}?")
            self.check_error()
            if int(manifest["bits"]) > 16 or int(manifest["sign"]) != 1 or manifest["type"].upper() not in ("NORM", "NORMAL"):
                raise ValueError("Only signed analog NORMAL waveforms up to 16 bits are supported in this version")
            length = int(manifest["length"])
            if length <= 0:
                raise RuntimeError("No acquired waveform data")
            with ((output / "samples.i16le").open("xb") if output is not None else BytesIO()) as data_file:
                for start in range(0, length, chunk_points):
                    end = min(start + chunk_points, length) - 1
                    self.write(f":WAVEFORM:START {start}")
                    self.write(f":WAVEFORM:END {end}")
                    # VISA reads IEEE definite-length block independently of embedded LF bytes.
                    data = self.instrument.query_binary_values(":WAVEFORM:SEND?", datatype="B", container=bytes)
                    self.check_error()
                    if len(data) != (end - start + 1) * 2:
                        raise RuntimeError("Waveform block length mismatch")
                    data_file.write(data)
                    manifest["points_written"] += len(data) // 2
                if output is None:
                    payload = data_file.getvalue()
            self.require_idle()
            manifest["complete"] = True
        except Exception as error:
            manifest["error"] = str(error)
            raise
        finally:
            if manifest_path is not None:
                manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8")
        return {"samples": payload, **manifest} if output is None else {"output": str(output.resolve()), **manifest}


def main():
    parser = argparse.ArgumentParser(description="DL350 USB control; JSON results, no implicit acquisition")
    parser.add_argument("--address", help="Exact USB VISA address from discover")
    commands = parser.add_subparsers(dest="action", required=True)
    for name in ("discover", "status", "start", "stop"):
        commands.add_parser(name)
    configure = commands.add_parser("configure-recorder")
    configure.add_argument("--sample-rate", type=float, required=True)
    configure.add_argument("--seconds", type=int, required=True)
    wait = commands.add_parser("wait")
    wait.add_argument("--timeout", type=float, required=True)
    export = commands.add_parser("export")
    export.add_argument("--trace", required=True)
    export.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    recorder = None
    try:
        if args.action == "discover":
            result = {"usb_resources": discover_usb(), "note": "Addresses only; verify identity with status"}
        else:
            if not args.address:
                parser.error("--address is required except for discover")
            recorder = Recorder(args.address)
            if args.action == "configure-recorder":
                result = recorder.configure_recorder(args.sample_rate, args.seconds)
            elif args.action == "wait":
                result = recorder.wait_idle(args.timeout)
            elif args.action == "export":
                result = recorder.export(args.trace, args.output)
            else:
                result = getattr(recorder, args.action)()
        print(json.dumps({"ok": True, "result": result}, ensure_ascii=False))
    except Exception as error:
        print(json.dumps({"ok": False, "error": str(error)}, ensure_ascii=False))
        return 1
    finally:
        if recorder is not None:
            recorder.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
