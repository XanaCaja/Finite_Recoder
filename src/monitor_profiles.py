"""One saved configuration for DL350, Alicat and the ordered power list."""

import json
from dataclasses import asdict, dataclass

from PySide6.QtCore import QSettings

from alicat import AlicatConfig
from monitor import TRACES
from power_rtu import PowerProfile


KEY = 'monitor/config'


@dataclass(frozen=True)
class MonitorProfile:
    period: float = 0.5
    traces: tuple = TRACES
    alicat: AlicatConfig = AlicatConfig()
    collect_flow: bool = False
    supplies: tuple = ()

    def validate(self):
        if not 0.02 <= self.period <= 60 or any(trace not in TRACES for trace in self.traces):
            raise ValueError('DL350 的查询周期或通道列表无效')
        self.alicat.validate(require_port=self.collect_flow)
        ports = {self.alicat.port: 'Alicat'} if self.alicat.port else {}
        ids = set()
        for profile in self.supplies:
            try:
                profile.validate(require_connection=profile.enabled)
            except ValueError as error:
                raise ValueError(f'{profile.name}：{error}') from error
            if profile.uid in ids:
                raise ValueError('电源编号重复')
            ids.add(profile.uid)
            if profile.port:
                if profile.port in ports:
                    raise ValueError(f'{profile.name} 与 {ports[profile.port]} 使用了同一个 {profile.port}')
                ports[profile.port] = profile.name


def load_profile(settings):
    def alicat_config(raw):
        raw = dict(raw)
        raw.pop('volume_unit', None)
        if isinstance(raw.get('port'), str):
            raw['port'] = raw['port'].strip().upper()
        return AlicatConfig(**raw)

    try:
        if settings.contains(KEY):
            raw = json.loads(settings.value(KEY, type=str))
            profile = MonitorProfile(period=raw['period'], traces=tuple(raw['traces']),
                                     alicat=alicat_config(raw['alicat']), collect_flow=raw['collect_flow'],
                                     supplies=tuple(PowerProfile(**entry) for entry in raw['supplies']))
        else:
            old = json.loads(settings.value('alicat/config', '{}', type=str))
            profile = MonitorProfile(alicat=alicat_config(old))
        profile.validate()
        return profile
    except (TypeError, ValueError, KeyError):
        return MonitorProfile()


def save_profile(settings, profile):
    settings.setValue(KEY, json.dumps(asdict(profile), ensure_ascii=False))
    settings.sync()
    return settings.status() == QSettings.Status.NoError
