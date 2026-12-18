# -*- coding: utf-8 -*-
"""
IC_AUTOTEST - 弹窗/信号数据库 (自动生成, 勿手改)
====================================================
由 generate_from_xlsx.py 从《徐工IC报警弹窗测试用例_新.xlsx》+ E20 CAN矩阵生成。
信号布局: 优先CAN矩阵(can_matrix.json)位定义; 未覆盖项用默认布局(见signal_coverage.md)。
重新生成: python generate_from_xlsx.py
"""
from can_interface import MessageDef, SignalDef


MESSAGES = {
    "MSG_18A12721": MessageDef(
        name="MSG_18A12721", msg_id=int("0x18A12721", 16),
        cycle_ms=100, extended=True,
        signals={
            "BDM_KeyBattLoWarn": SignalDef(start_bit=47, length=1, scale=1, offset=0, init=0),
            "BDM_KeyNotInCarWarn": SignalDef(start_bit=48, length=1, scale=1, offset=0, init=0),
        },
    ),
    "MSG_18F345D0": MessageDef(
        name="MSG_18F345D0", msg_id=int("0x18F345D0", 16),
        cycle_ms=100, extended=True,
        signals={
            "CCU_VehFltLvl": SignalDef(start_bit=59, length=3, scale=1, offset=0, init=0),
            "CCU_WtrKettleFltLvl": SignalDef(start_bit=0, length=1, scale=1.0, offset=0.0, init=0),
        },
    ),
    "MSG_18F348D0": MessageDef(
        name="MSG_18F348D0", msg_id=int("0x18F348D0", 16),
        cycle_ms=100, extended=True,
        signals={
            "CCU_LimpSts": SignalDef(start_bit=42, length=2, scale=1, offset=0, init=0),
            "CCU_SpdLimFailSts": SignalDef(start_bit=14, length=1, scale=1, offset=0, init=0),
        },
    ),
    "MSG_18F34ED0": MessageDef(
        name="MSG_18F34ED0", msg_id=int("0x18F34ED0", 16),
        cycle_ms=100, extended=True,
        signals={
            "CCU_ShiftFailrMsg": SignalDef(start_bit=16, length=8, scale=1, offset=0, init=0),
            "CCU_WhlDftlLockErrorSts": SignalDef(start_bit=33, length=1, scale=1, offset=0, init=0),
            "CCU_WhlDftlLockShiftWarn": SignalDef(start_bit=35, length=3, scale=1, offset=0, init=0),
            "CCU_WhlDftlLockSts": SignalDef(start_bit=38, length=1, scale=1, offset=0, init=0),
        },
    ),
    "MSG_18F481FB": MessageDef(
        name="MSG_18F481FB", msg_id=int("0x18F481FB", 16),
        cycle_ms=100, extended=True,
        signals={
            "TBOX_GeographicfenceNoti": SignalDef(start_bit=40, length=1, scale=1, offset=0, init=0),
        },
    ),
    "MSG_18F66321": MessageDef(
        name="MSG_18F66321", msg_id=int("0x18F66321", 16),
        cycle_ms=100, extended=True,
        signals={
            "BDM_IMMOWarn": SignalDef(start_bit=43, length=1, scale=1, offset=0, init=0),
        },
    ),
    "MSG_18FE1250": MessageDef(
        name="MSG_18FE1250", msg_id=int("0x18FE1250", 16),
        cycle_ms=100, extended=True,
        signals={
            "EPB_LowPreRelParkLimit": SignalDef(start_bit=18, length=2, scale=1, offset=0, init=0),
            "EPB_SysFlt": SignalDef(start_bit=0, length=1, scale=1.0, offset=0.0, init=0),
            "EPB_WarmingStatus": SignalDef(start_bit=44, length=2, scale=1, offset=0, init=0),
        },
    ),
    "MSG_18FEBF00": MessageDef(
        name="MSG_18FEBF00", msg_id=int("0x18FEBF00", 16),
        cycle_ms=100, extended=True,
        signals={
            "RemoteHVLock": SignalDef(start_bit=0, length=1, scale=1.0, offset=0.0, init=0),
        },
    ),
    "MSG_18FECA0B": MessageDef(
        name="MSG_18FECA0B", msg_id=int("0x18FECA0B", 16),
        cycle_ms=100, extended=True,
        signals={
            "ABS_ESC_MalfunctionIndcrLamp": SignalDef(start_bit=6, length=2, scale=1, offset=0, init=0),
            "DM1_FAULT": SignalDef(start_bit=6, length=2, scale=1, offset=0, init=0),
        },
    ),
    "MSG_18FECA2A": MessageDef(
        name="MSG_18FECA2A", msg_id=int("0X18FECA2A", 16),
        cycle_ms=100, extended=True,
        signals={
            "DM1_FAULT": SignalDef(start_bit=6, length=2, scale=1.0, offset=0.0, init=0),
        },
    ),
    "MSG_18FECA2F": MessageDef(
        name="MSG_18FECA2F", msg_id=int("0X18FECA2F", 16),
        cycle_ms=100, extended=True,
        signals={
            "DM1_FAULT": SignalDef(start_bit=6, length=2, scale=1, offset=0, init=0),
        },
    ),
    "MSG_18FECA40": MessageDef(
        name="MSG_18FECA40", msg_id=int("0X18FECA40", 16),
        cycle_ms=100, extended=True,
        signals={
            "DM1_FAULT": SignalDef(start_bit=6, length=2, scale=1, offset=0, init=0),
        },
    ),
    "MSG_18FECA50": MessageDef(
        name="MSG_18FECA50", msg_id=int("0X18FECA50", 16),
        cycle_ms=100, extended=True,
        signals={
            "DM1_FAULT": SignalDef(start_bit=0, length=2, scale=1, offset=0, init=0),
        },
    ),
    "MSG_18FECA9B": MessageDef(
        name="MSG_18FECA9B", msg_id=int("0X18FECA9B", 16),
        cycle_ms=100, extended=True,
        signals={
            "DM1_FAULT": SignalDef(start_bit=6, length=2, scale=1.0, offset=0.0, init=0),
        },
    ),
    "MSG_18FEF000": MessageDef(
        name="MSG_18FEF000", msg_id=int("0x18FEF000", 16),
        cycle_ms=1000, extended=True,
        signals={
            "TPMS_FastLeak": SignalDef(start_bit=0, length=1, scale=1.0, offset=0.0, init=0),
            "TPMS_HighTemp": SignalDef(start_bit=0, length=1, scale=1.0, offset=0.0, init=0),
            "TPMS_LowBatt": SignalDef(start_bit=0, length=1, scale=1.0, offset=0.0, init=0),
            "TPMS_PressureAbnormal": SignalDef(start_bit=0, length=1, scale=1.0, offset=0.0, init=0),
            "TPMS_SensorLost": SignalDef(start_bit=0, length=1, scale=1.0, offset=0.0, init=0),
        },
    ),
    "MSG_18FEF100": MessageDef(
        name="MSG_18FEF100", msg_id=int("0x18FEF100", 16),
        cycle_ms=100, extended=True,
        signals={
            "ACC_FltExit": SignalDef(start_bit=0, length=1, scale=1.0, offset=0.0, init=0),
            "ACC_TakeOverReq": SignalDef(start_bit=0, length=1, scale=1.0, offset=0.0, init=0),
            "CCU_VehSpd": SignalDef(start_bit=8, length=16, scale=0.00390625, offset=0, init=0),
        },
    ),
    "MSG_18FEF200": MessageDef(
        name="MSG_18FEF200", msg_id=int("0X18FEF200", 16),
        cycle_ms=100, extended=True,
        signals={
        },
    ),
    "MSG_18FEF300": MessageDef(
        name="MSG_18FEF300", msg_id=int("0X18FEF300", 16),
        cycle_ms=100, extended=True,
        signals={
            "DMS_DangerBeh": SignalDef(start_bit=0, length=1, scale=1.0, offset=0.0, init=0),
            "DMS_DriverAway": SignalDef(start_bit=0, length=1, scale=1.0, offset=0.0, init=0),
        },
    ),
    "MSG_18FF0000": MessageDef(
        name="MSG_18FF0000", msg_id=int("0x18FF0000", 16),
        cycle_ms=1000, extended=True,
        signals={
            "MntRemind": SignalDef(start_bit=0, length=1, scale=1.0, offset=0.0, init=0),
            "TimerRemind": SignalDef(start_bit=0, length=1, scale=1.0, offset=0.0, init=0),
        },
    ),
    "MSG_18FF00E0": MessageDef(
        name="MSG_18FF00E0", msg_id=int("0x18FF00E0", 16),
        cycle_ms=100, extended=True,
        signals={
            "LampFltSt": SignalDef(start_bit=0, length=1, scale=1.0, offset=0.0, init=0),
            "PosLampNotOffWarn": SignalDef(start_bit=0, length=1, scale=1.0, offset=0.0, init=0),
        },
    ),
    "MSG_18FF06F3": MessageDef(
        name="MSG_18FF06F3", msg_id=int("0x18FF06F3", 16),
        cycle_ms=100, extended=True,
        signals={
            "BMS_BMSFltCode": SignalDef(start_bit=16, length=8, scale=1, offset=0, init=0),
            "BMS_BMSFltLvl": SignalDef(start_bit=4, length=4, scale=1, offset=0, init=0),
            "BMS_ExtPwrSpySt": SignalDef(start_bit=0, length=1, scale=1.0, offset=0.0, init=0),
            "BMS_InsuFlt": SignalDef(start_bit=0, length=1, scale=1.0, offset=0.0, init=0),
            "BMS_OvrTmpWarn": SignalDef(start_bit=0, length=1, scale=1.0, offset=0.0, init=0),
            "BMS_ThermRunawaySt": SignalDef(start_bit=0, length=1, scale=1.0, offset=0.0, init=0),
        },
    ),
    "MSG_18FF0717": MessageDef(
        name="MSG_18FF0717", msg_id=int("0x18FF0717", 16),
        cycle_ms=100, extended=True,
        signals={
            "IDCU_DMSAlrmLvl": SignalDef(start_bit=4, length=2, scale=1, offset=0, init=3),
            "IDCU_DMSDistractionWarn": SignalDef(start_bit=6, length=2, scale=1, offset=0, init=3),
        },
    ),
    "MSG_18FF0A03": MessageDef(
        name="MSG_18FF0A03", msg_id=int("0x18FF0A03", 16),
        cycle_ms=100, extended=True,
        signals={
            "RCDM_GearMFltLvl": SignalDef(start_bit=61, length=2, scale=1, offset=0, init=0),
        },
    ),
    "MSG_18FF0B03": MessageDef(
        name="MSG_18FF0B03", msg_id=int("0x18FF0B03", 16),
        cycle_ms=100, extended=True,
        signals={
            "RCDM_GearRFltLvl": SignalDef(start_bit=61, length=2, scale=1, offset=0, init=0),
        },
    ),
    "MSG_18FF0E3A": MessageDef(
        name="MSG_18FF0E3A", msg_id=int("0x18FF0E3A", 16),
        cycle_ms=100, extended=True,
        signals={
            "TMS_FaultCode": SignalDef(start_bit=8, length=12, scale=1, offset=0, init=0),
        },
    ),
    "MSG_18FF11F0": MessageDef(
        name="MSG_18FF11F0", msg_id=int("0x18FF11F0", 16),
        cycle_ms=100, extended=True,
        signals={
            "MCUM_Fault_LevMCUM": SignalDef(start_bit=8, length=3, scale=1, offset=0, init=0),
        },
    ),
    "MSG_18FF12F0": MessageDef(
        name="MSG_18FF12F0", msg_id=int("0x18FF12F0", 16),
        cycle_ms=100, extended=True,
        signals={
            "MCUM_Mot_HiTemp_FlgMCUM": SignalDef(start_bit=11, length=2, scale=1, offset=0, init=0),
        },
    ),
    "MSG_18FF16A9": MessageDef(
        name="MSG_18FF16A9", msg_id=int("0x18FF16A9", 16),
        cycle_ms=100, extended=True,
        signals={
            "DEPS_DEPSFltCod": SignalDef(start_bit=56, length=6, scale=1, offset=0, init=0),
        },
    ),
    "MSG_18FF21A0": MessageDef(
        name="MSG_18FF21A0", msg_id=int("0x18FF21A0", 16),
        cycle_ms=100, extended=True,
        signals={
            "DCDC_DCDCFltCod": SignalDef(start_bit=48, length=8, scale=1, offset=0, init=0),
        },
    ),
    "MSG_18FF21F1": MessageDef(
        name="MSG_18FF21F1", msg_id=int("0x18FF21F1", 16),
        cycle_ms=100, extended=True,
        signals={
            "MCUR_Fault_LevMCUR": SignalDef(start_bit=8, length=3, scale=1, offset=0, init=0),
        },
    ),
    "MSG_18FF22A1": MessageDef(
        name="MSG_18FF22A1", msg_id=int("0x18FF22A1", 16),
        cycle_ms=100, extended=True,
        signals={
            "EPS_EPSFltCod": SignalDef(start_bit=48, length=8, scale=1, offset=0, init=0),
        },
    ),
    "MSG_18FF23A2": MessageDef(
        name="MSG_18FF23A2", msg_id=int("0x18FF23A2", 16),
        cycle_ms=100, extended=True,
        signals={
            "EAC_EACFltCod": SignalDef(start_bit=48, length=8, scale=1, offset=0, init=0),
        },
    ),
    "MSG_18FF8000": MessageDef(
        name="MSG_18FF8000", msg_id=int("0x18FF8000", 16),
        cycle_ms=100, extended=True,
        signals={
            "KeyInsertSt": SignalDef(start_bit=0, length=1, scale=1.0, offset=0.0, init=0),
        },
    ),
    "MSG_18FFD02A": MessageDef(
        name="MSG_18FFD02A", msg_id=int("0x18FFD02A", 16),
        cycle_ms=100, extended=True,
        signals={
            "FCS_TSRWarnReq": SignalDef(start_bit=56, length=3, scale=1, offset=0, init=0),
            "IDD_ADASLDSHandsOffWarn": SignalDef(start_bit=54, length=2, scale=1, offset=0, init=0),
        },
    ),
}

# key: "报文名.信号名" 或 "报文名.信号名@触发值"（多值枚举展开）
# trigger: 触发值; text: 弹窗文字; duration_ms: 0=持续显示
POPUP_RULES = {

    "MSG_18A12721.BDM_KeyBattLoWarn": {
        "trigger": 1, "text": "钥匙电量低，请更换电池",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "KeyLowBattWarn",
    },
    "MSG_18A12721.BDM_KeyBattLoWarn@1": {
        "trigger": 1, "text": "钥匙电量低，请更换电池",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "KeyLowBattWarn",
    },
    "MSG_18A12721.BDM_KeyNotInCarWarn": {
        "trigger": 1, "text": "钥匙已离开车辆",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "KeyAwayWarn",
    },
    "MSG_18A12721.BDM_KeyNotInCarWarn@1": {
        "trigger": 1, "text": "钥匙已离开车辆",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "KeyAwayWarn",
    },
    "MSG_18F345D0.CCU_VehFltLvl": {
        "trigger": 4, "text": "车辆即将断电，请立即停车",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "CCU_VehFltLvl",
    },
    "MSG_18F345D0.CCU_VehFltLvl@4": {
        "trigger": 4, "text": "车辆即将断电，请立即停车",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "CCU_VehFltLvl",
    },
    "MSG_18F345D0.CCU_WtrKettleFltLvl": {
        "trigger": 1, "text": "水壶液位低，请添加",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "CCU_WtrKettleFltLvl",
    },
    "MSG_18F345D0.CCU_WtrKettleFltLvl@1": {
        "trigger": 1, "text": "水壶液位低，请添加",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "CCU_WtrKettleFltLvl",
    },
    "MSG_18F348D0.CCU_LimpSts": {
        "trigger": 1, "text": "跛行模式",
        "duration_ms": 0, "priority": 0, "fault_list": False,
        "logic_name": "CCU_LimpSts",
    },
    "MSG_18F348D0.CCU_LimpSts@1": {
        "trigger": 1, "text": "跛行模式",
        "duration_ms": 0, "priority": 0, "fault_list": False,
        "logic_name": "CCU_LimpSts",
    },
    "MSG_18F348D0.CCU_SpdLimFailSts": {
        "trigger": 1, "text": "限速功能失效",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "CCU_SpdLmtFail",
    },
    "MSG_18F348D0.CCU_SpdLimFailSts@1": {
        "trigger": 1, "text": "限速功能失效",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "CCU_SpdLmtFail",
    },
    "MSG_18F34ED0.CCU_ShiftFailrMsg": {
        "trigger": 1, "text": "请移除充电枪",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "CCU_ShiftFailrMsg",
    },
    "MSG_18F34ED0.CCU_ShiftFailrMsg@1": {
        "trigger": 1, "text": "换挡失败信息提醒（多值）",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "CCU_ShiftFailrMsg",
    },
    "MSG_18F34ED0.CCU_ShiftFailrMsg@2": {
        "trigger": 2, "text": "请移除放电枪",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "CCU_ShiftFailrMsg",
    },
    "MSG_18F34ED0.CCU_ShiftFailrMsg@3": {
        "trigger": 3, "text": "请启动车辆",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "CCU_ShiftFailrMsg",
    },
    "MSG_18F34ED0.CCU_ShiftFailrMsg@4": {
        "trigger": 4, "text": "请检查车门与安全带状态",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "CCU_ShiftFailrMsg",
    },
    "MSG_18F34ED0.CCU_ShiftFailrMsg@5": {
        "trigger": 5, "text": "请踩制动",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "CCU_ShiftFailrMsg",
    },
    "MSG_18F34ED0.CCU_ShiftFailrMsg@6": {
        "trigger": 6, "text": "车速与请求挡位方向不一致",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "CCU_ShiftFailrMsg",
    },
    "MSG_18F34ED0.CCU_ShiftFailrMsg@7": {
        "trigger": 7, "text": "车辆未静止",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "CCU_ShiftFailrMsg",
    },
    "MSG_18F34ED0.CCU_WhlDftlLockErrorSts": {
        "trigger": 1, "text": "轮间差速锁故障",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "CCU_WhlDftlLockFlt",
    },
    "MSG_18F34ED0.CCU_WhlDftlLockErrorSts@1": {
        "trigger": 1, "text": "轮间差速锁故障",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "CCU_WhlDftlLockFlt",
    },
    "MSG_18F34ED0.CCU_WhlDftlLockShiftWarn": {
        "trigger": 1, "text": "轮间差速锁禁止锁止",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "CCU_WhlDftlLockShiftWarn",
    },
    "MSG_18F34ED0.CCU_WhlDftlLockShiftWarn@1": {
        "trigger": 1, "text": "轮间差速锁禁止锁止",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "CCU_WhlDftlLockShiftWarn",
    },
    "MSG_18F34ED0.CCU_WhlDftlLockSts": {
        "trigger": 1, "text": "轮间差速锁已锁止",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "CCU_WhlDftlLockSts",
    },
    "MSG_18F34ED0.CCU_WhlDftlLockSts@1": {
        "trigger": 1, "text": "轮间差速锁已锁止",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "CCU_WhlDftlLockSts",
    },
    "MSG_18F481FB.TBOX_GeographicfenceNoti": {
        "trigger": 1, "text": "已进入地理围栏区域",
        "duration_ms": 15000, "priority": 0, "fault_list": False,
        "logic_name": "GeoFenceWarn",
    },
    "MSG_18F481FB.TBOX_GeographicfenceNoti@1": {
        "trigger": 1, "text": "已进入地理围栏区域",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "GeoFenceWarn",
    },
    "MSG_18F66321.BDM_IMMOWarn": {
        "trigger": 1, "text": "IMMO认证失败",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "IMMO_AuthFail",
    },
    "MSG_18F66321.BDM_IMMOWarn@1": {
        "trigger": 1, "text": "IMMO认证失败",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "IMMO_AuthFail",
    },
    "MSG_18FE1250.EPB_LowPreRelParkLimit": {
        "trigger": 1, "text": "EPB功能限制",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "EPB_FuncLimit",
    },
    "MSG_18FE1250.EPB_LowPreRelParkLimit@1": {
        "trigger": 1, "text": "EPB功能限制",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "EPB_FuncLimit",
    },
    "MSG_18FE1250.EPB_SysFlt": {
        "trigger": 1, "text": "EPB系统故障",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "EPB_SysFlt",
    },
    "MSG_18FE1250.EPB_SysFlt@1": {
        "trigger": 1, "text": "EPB系统故障",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "EPB_SysFlt",
    },
    "MSG_18FE1250.EPB_WarmingStatus": {
        "trigger": 1, "text": "手动操作开关进行驻车",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "EPB_WarmingStatus",
    },
    "MSG_18FE1250.EPB_WarmingStatus@1": {
        "trigger": 1, "text": "手动操作开关进行驻车",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "EPB_WarmingStatus",
    },
    "MSG_18FEBF00.RemoteHVLock": {
        "trigger": 1, "text": "远程禁高压已激活",
        "duration_ms": 15000, "priority": 0, "fault_list": False,
        "logic_name": "RemoteHVLock",
    },
    "MSG_18FEBF00.RemoteHVLock@1": {
        "trigger": 1, "text": "远程禁高压已激活",
        "duration_ms": 15000, "priority": 0, "fault_list": False,
        "logic_name": "RemoteHVLock",
    },
    "MSG_18FECA0B.ABS_ESC_MalfunctionIndcrLamp": {
        "trigger": 1, "text": "ABS/ESC故障",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "DM1_ABS_ESC",
    },
    "MSG_18FECA0B.ABS_ESC_MalfunctionIndcrLamp@1": {
        "trigger": 1, "text": "ABS/ESC故障",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "DM1_ABS_ESC",
    },
    "MSG_18FEF000.TPMS_FastLeak": {
        "trigger": 1, "text": "轮胎快速漏气",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "TPMS_FastLeak",
    },
    "MSG_18FEF000.TPMS_FastLeak@1": {
        "trigger": 1, "text": "轮胎快速漏气",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "TPMS_FastLeak",
    },
    "MSG_18FEF000.TPMS_HighTemp": {
        "trigger": 1, "text": "胎压温度过高",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "TPMS_HighTemp",
    },
    "MSG_18FEF000.TPMS_HighTemp@1": {
        "trigger": 1, "text": "胎压温度过高",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "TPMS_HighTemp",
    },
    "MSG_18FEF000.TPMS_LowBatt": {
        "trigger": 1, "text": "胎压传感器电量低",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "TPMS_LowBatt",
    },
    "MSG_18FEF000.TPMS_LowBatt@1": {
        "trigger": 1, "text": "胎压传感器电量低",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "TPMS_LowBatt",
    },
    "MSG_18FEF000.TPMS_PressureAbnormal": {
        "trigger": 1, "text": "胎压异常",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "TPMS_PressureAbnormal",
    },
    "MSG_18FEF000.TPMS_PressureAbnormal@1": {
        "trigger": 1, "text": "胎压异常",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "TPMS_PressureAbnormal",
    },
    "MSG_18FEF000.TPMS_SensorLost": {
        "trigger": 1, "text": "胎压传感器丢失",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "TPMS_SensorLost",
    },
    "MSG_18FEF000.TPMS_SensorLost@1": {
        "trigger": 1, "text": "胎压传感器丢失",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "TPMS_SensorLost",
    },
    "MSG_18FEF100.ACC_FltExit": {
        "trigger": 1, "text": "ACC故障退出",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "ACC_FltExit",
    },
    "MSG_18FEF100.ACC_FltExit@1": {
        "trigger": 1, "text": "ACC故障退出",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "ACC_FltExit",
    },
    "MSG_18FEF100.ACC_TakeOverReq": {
        "trigger": 1, "text": "ACC请求接管",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "ACC_TakeOverReq",
    },
    "MSG_18FEF100.ACC_TakeOverReq@1": {
        "trigger": 1, "text": "ACC请求接管",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "ACC_TakeOverReq",
    },
    "MSG_18FEF300.DMS_DangerBeh": {
        "trigger": 1, "text": "危险驾驶行为警告",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "DMS_DangerBeh",
    },
    "MSG_18FEF300.DMS_DangerBeh@1": {
        "trigger": 1, "text": "危险驾驶行为警告",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "DMS_DangerBeh",
    },
    "MSG_18FEF300.DMS_DriverAway": {
        "trigger": 1, "text": "驾驶员离座警告",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "DMS_DriverAway",
    },
    "MSG_18FEF300.DMS_DriverAway@1": {
        "trigger": 1, "text": "驾驶员离座警告",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "DMS_DriverAway",
    },
    "MSG_18FF0000.MntRemind": {
        "trigger": 1, "text": "请及时保养车辆",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "MntRemind",
    },
    "MSG_18FF0000.MntRemind@1": {
        "trigger": 1, "text": "请及时保养车辆",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "MntRemind",
    },
    "MSG_18FF0000.TimerRemind": {
        "trigger": 1, "text": "Timer提醒",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "TimerRemind",
    },
    "MSG_18FF0000.TimerRemind@1": {
        "trigger": 1, "text": "Timer提醒",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "TimerRemind",
    },
    "MSG_18FF00E0.LampFltSt": {
        "trigger": 1, "text": "灯光故障",
        "duration_ms": 0, "priority": 0, "fault_list": False,
        "logic_name": "LampFltSt",
    },
    "MSG_18FF00E0.LampFltSt@1": {
        "trigger": 1, "text": "灯光故障",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "LampFltSt",
    },
    "MSG_18FF00E0.PosLampNotOffWarn": {
        "trigger": 1, "text": "位置灯未关",
        "duration_ms": 0, "priority": 0, "fault_list": False,
        "logic_name": "PosLampNotOffWarn",
    },
    "MSG_18FF00E0.PosLampNotOffWarn@1": {
        "trigger": 1, "text": "位置灯未关",
        "duration_ms": 0, "priority": 0, "fault_list": False,
        "logic_name": "PosLampNotOffWarn",
    },
    "MSG_18FF06F3.BMS_BMSFltCode": {
        "trigger": 4, "text": "BMS系统故障：故障码",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "BMSFltCode",
    },
    "MSG_18FF06F3.BMS_BMSFltCode@3": {
        "trigger": 3, "text": "BMS系统故障：故障码3",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "BMSFltCode",
    },
    "MSG_18FF06F3.BMS_BMSFltCode@4": {
        "trigger": 4, "text": "BMS系统故障：故障码",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "BMSFltCode",
    },
    "MSG_18FF06F3.BMS_BMSFltCode@83": {
        "trigger": 83, "text": "BMS系统故障：故障码83",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "BMSFltCode",
    },
    "MSG_18FF06F3.BMS_BMSFltCode@98": {
        "trigger": 98, "text": "BMS系统故障：故障码98",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "BMSFltCode",
    },
    "MSG_18FF06F3.BMS_BMSFltLvl": {
        "trigger": 1, "text": "BMS故障",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "BMS_FaultLev",
    },
    "MSG_18FF06F3.BMS_BMSFltLvl@1": {
        "trigger": 1, "text": "BMS故障",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "BMS_FaultLev",
    },
    "MSG_18FF06F3.BMS_ExtPwrSpySt": {
        "trigger": 1, "text": "对外放电中",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "BMS_ExtPwrSpySt",
    },
    "MSG_18FF06F3.BMS_ExtPwrSpySt@1": {
        "trigger": 1, "text": "对外放电中",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "BMS_ExtPwrSpySt",
    },
    "MSG_18FF06F3.BMS_InsuFlt": {
        "trigger": 1, "text": "高压绝缘故障",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "BMS_InsuFlt",
    },
    "MSG_18FF06F3.BMS_InsuFlt@1": {
        "trigger": 1, "text": "高压绝缘故障",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "BMS_InsuFlt",
    },
    "MSG_18FF06F3.BMS_OvrTmpWarn": {
        "trigger": 1, "text": "电池过温报警",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "BMS_OvrTmpWarn",
    },
    "MSG_18FF06F3.BMS_OvrTmpWarn@1": {
        "trigger": 1, "text": "电池过温报警",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "BMS_OvrTmpWarn",
    },
    "MSG_18FF06F3.BMS_ThermRunawaySt": {
        "trigger": 1, "text": "电池热失控！请立即远离",
        "duration_ms": 0, "priority": 0, "fault_list": False,
        "logic_name": "BMS_ThermRunawaySt",
    },
    "MSG_18FF06F3.BMS_ThermRunawaySt@1": {
        "trigger": 1, "text": "电池热失控！请立即远离",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "BMS_ThermRunawaySt",
    },
    "MSG_18FF0717.IDCU_DMSAlrmLvl": {
        "trigger": 1, "text": "疲劳驾驶警告",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "DMS_FatigueLvl",
    },
    "MSG_18FF0717.IDCU_DMSAlrmLvl@1": {
        "trigger": 1, "text": "疲劳驾驶警告",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "DMS_FatigueLvl",
    },
    "MSG_18FF0717.IDCU_DMSDistractionWarn": {
        "trigger": 1, "text": "分心驾驶警告",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "DMS_DistractionLvl",
    },
    "MSG_18FF0717.IDCU_DMSDistractionWarn@1": {
        "trigger": 1, "text": "分心驾驶警告",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "DMS_DistractionLvl",
    },
    "MSG_18FF0A03.RCDM_GearMFltLvl": {
        "trigger": 1, "text": "变速箱故障",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "CCU_GbxFltlvl",
    },
    "MSG_18FF0A03.RCDM_GearMFltLvl@1": {
        "trigger": 1, "text": "变速箱故障",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "CCU_GbxFltlvl",
    },
    "MSG_18FF0B03.RCDM_GearRFltLvl": {
        "trigger": 1, "text": "变速箱：故障码",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "FltLvl",
    },
    "MSG_18FF0B03.RCDM_GearRFltLvl@1": {
        "trigger": 1, "text": "变速箱：故障码",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "FltLvl",
    },
    "MSG_18FF0E3A.TMS_FaultCode": {
        "trigger": 1, "text": "TMS：故障码",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "FaultCode",
    },
    "MSG_18FF0E3A.TMS_FaultCode@1": {
        "trigger": 1, "text": "TMS：故障码",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "FaultCode",
    },
    "MSG_18FF11F0.MCUM_Fault_LevMCUM": {
        "trigger": 1, "text": "电机故障告警",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "MTR_FltWarn",
    },
    "MSG_18FF11F0.MCUM_Fault_LevMCUM@1": {
        "trigger": 1, "text": "电机故障告警",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "MTR_FltWarn",
    },
    "MSG_18FF12F0.MCUM_Mot_HiTemp_FlgMCUM": {
        "trigger": 1, "text": "电机过温告警",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "MTR_OvrTmpWarn",
    },
    "MSG_18FF12F0.MCUM_Mot_HiTemp_FlgMCUM@1": {
        "trigger": 1, "text": "电机过温告警",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "MTR_OvrTmpWarn",
    },
    "MSG_18FF16A9.DEPS_DEPSFltCod": {
        "trigger": 1, "text": "DEPS控制器：故障码",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "DEPSFltCod",
    },
    "MSG_18FF16A9.DEPS_DEPSFltCod@1": {
        "trigger": 1, "text": "DEPS控制器：故障码",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "DEPSFltCod",
    },
    "MSG_18FF21A0.DCDC_DCDCFltCod": {
        "trigger": 1, "text": "DCDC：故障码",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "DCDCFltCod",
    },
    "MSG_18FF21A0.DCDC_DCDCFltCod@1": {
        "trigger": 1, "text": "DCDC：故障码",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "DCDCFltCod",
    },
    "MSG_18FF21F1.MCUR_Fault_LevMCUR": {
        "trigger": 1, "text": "电机：故障码",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "FaultLev",
    },
    "MSG_18FF21F1.MCUR_Fault_LevMCUR@1": {
        "trigger": 1, "text": "电机：故障码",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "FaultLev",
    },
    "MSG_18FF22A1.EPS_EPSFltCod": {
        "trigger": 1, "text": "EPS控制器：故障码",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "EPSFltCod",
    },
    "MSG_18FF22A1.EPS_EPSFltCod@1": {
        "trigger": 1, "text": "EPS控制器：故障码",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "EPSFltCod",
    },
    "MSG_18FF23A2.EAC_EACFltCod": {
        "trigger": 1, "text": "EAC控制器：故障码",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "EACFltCod",
    },
    "MSG_18FF23A2.EAC_EACFltCod@1": {
        "trigger": 1, "text": "EAC控制器：故障码",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "EACFltCod",
    },
    "MSG_18FF8000.KeyInsertSt": {
        "trigger": 1, "text": "请插入钥匙",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "KeyInsertSt",
    },
    "MSG_18FF8000.KeyInsertSt@1": {
        "trigger": 1, "text": "请插入钥匙",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "KeyInsertSt",
    },
    "MSG_18FFD02A.FCS_TSRWarnReq": {
        "trigger": 1, "text": "注意前方警告标志",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "TSR_WarnSign",
    },
    "MSG_18FFD02A.FCS_TSRWarnReq@1": {
        "trigger": 1, "text": "注意前方警告标志",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "TSR_WarnSign",
    },
    "MSG_18FFD02A.IDD_ADASLDSHandsOffWarn": {
        "trigger": 1, "text": "请握紧方向盘",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "FCS_ADASLDSHandsOffWarn",
    },
    "MSG_18FFD02A.IDD_ADASLDSHandsOffWarn@1": {
        "trigger": 1, "text": "请握紧方向盘",
        "duration_ms": 3000, "priority": 0, "fault_list": False,
        "logic_name": "FCS_ADASLDSHandsOffWarn",
    },
}


ALIAS = {
    # 逻辑信号名 → 矩阵真实信号名（生成时核对）

    "ACC_FltExit": "ACC_FltExit",
    "ACC_TakeOverReq": "ACC_TakeOverReq",
    "BMSFltCode": "BMS_BMSFltCode",
    "BMS_ExtPwrSpySt": "BMS_ExtPwrSpySt",
    "BMS_FaultLev": "BMS_BMSFltLvl",
    "BMS_InsuFlt": "BMS_InsuFlt",
    "BMS_OvrTmpWarn": "BMS_OvrTmpWarn",
    "BMS_ThermRunawaySt": "BMS_ThermRunawaySt",
    "CCU_GbxFltlvl": "RCDM_GearMFltLvl",
    "CCU_LimpSts": "CCU_LimpSts",
    "CCU_LimpSts_REAL": "CCU_LimpSts",
    "CCU_ShiftFailrMsg": "CCU_ShiftFailrMsg",
    "CCU_SpdLmtFail": "CCU_SpdLimFailSts",
    "CCU_VehFltLvl": "CCU_VehFltLvl",
    "CCU_VehSpd": "CCU_VehSpd",
    "CCU_WhlDftlLockFlt": "CCU_WhlDftlLockErrorSts",
    "CCU_WhlDftlLockShiftWarn": "CCU_WhlDftlLockShiftWarn",
    "CCU_WhlDftlLockSts": "CCU_WhlDftlLockSts",
    "CCU_WtrKettleFltLvl": "CCU_WtrKettleFltLvl",
    "DCDCFltCod": "DCDC_DCDCFltCod",
    "DEPSFltCod": "DEPS_DEPSFltCod",
    "DM1_ABS_ESC": "ABS_ESC_MalfunctionIndcrLamp",
    "DMS_DistractionLvl": "IDCU_DMSDistractionWarn",
    "DMS_FatigueLvl": "IDCU_DMSAlrmLvl",
    "EACFltCod": "EAC_EACFltCod",
    "EPB_FuncLimit": "EPB_LowPreRelParkLimit",
    "EPB_SysFlt": "EPB_SysFlt",
    "EPB_WarmingStatus": "EPB_WarmingStatus",
    "EPSFltCod": "EPS_EPSFltCod",
    "FCS_ADASLDSHandsOffWarn": "IDD_ADASLDSHandsOffWarn",
    "FaultCode": "TMS_FaultCode",
    "FaultLev": "MCUR_Fault_LevMCUR",
    "FltLvl": "RCDM_GearRFltLvl",
    "GeoFenceWarn": "TBOX_GeographicfenceNoti",
    "IMMO_AuthFail": "BDM_IMMOWarn",
    "KeyAwayWarn": "BDM_KeyNotInCarWarn",
    "KeyInsertSt": "KeyInsertSt",
    "KeyLowBattWarn": "BDM_KeyBattLoWarn",
    "LampFltSt": "LampFltSt",
    "MTR_FltWarn": "MCUM_Fault_LevMCUM",
    "MTR_OvrTmpWarn": "MCUM_Mot_HiTemp_FlgMCUM",
    "MntRemind": "MntRemind",
    "PosLampNotOffWarn": "PosLampNotOffWarn",
    "RemoteHVLock": "RemoteHVLock",
    "TPMS_FastLeak": "TPMS_FastLeak",
    "TPMS_HighTemp": "TPMS_HighTemp",
    "TPMS_LowBatt": "TPMS_LowBatt",
    "TPMS_PressureAbnormal": "TPMS_PressureAbnormal",
    "TPMS_SensorLost": "TPMS_SensorLost",
    "TSR_WarnSign": "FCS_TSRWarnReq",
    "TimerRemind": "TimerRemind",
}


def rules_for_simulator() -> dict:
    """生成模拟器策略表（含多值枚举展开与CAN周期）"""
    out = {}
    for key, r in POPUP_RULES.items():
        msg_name, sig = key.split("@", 1)[0].split(".", 1)
        cycle = MESSAGES[msg_name].cycle_ms
        out[key] = {
            "msg": msg_name, "signal": sig,
            "trigger": r["trigger"], "text": r["text"],
            "duration_ms": r["duration_ms"], "cycle_ms": cycle,
        }
    return out
