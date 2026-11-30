"""gNMI protobuf messages, loaded into a private descriptor pool.

The schema comes from the official openconfig/gnmi protos (``proto/``, Apache-2.0),
compiled into ``gnmi.desc`` with::

    python -m grpc_tools.protoc -Iproto -I<grpc_tools>/_proto --include_imports \\
        --descriptor_set_out=gnmi.desc proto/gnmi.proto

A private pool avoids clashing with client libraries (e.g. pygnmi) that register
their own copy of ``gnmi.proto`` in the default pool within the same process,
and avoids generated-code/runtime version coupling.
"""

from __future__ import annotations

from pathlib import Path

from google.protobuf import descriptor_pb2, descriptor_pool, message_factory

_fds = descriptor_pb2.FileDescriptorSet.FromString((Path(__file__).parent / "gnmi.desc").read_bytes())
POOL = descriptor_pool.DescriptorPool()
for _f in _fds.file:
    POOL.Add(_f)


def _msg(name: str):
    return message_factory.GetMessageClass(POOL.FindMessageTypeByName(f"gnmi.{name}"))


CapabilityRequest = _msg("CapabilityRequest")
CapabilityResponse = _msg("CapabilityResponse")
GetRequest = _msg("GetRequest")
GetResponse = _msg("GetResponse")
SetRequest = _msg("SetRequest")
SetResponse = _msg("SetResponse")
SubscribeRequest = _msg("SubscribeRequest")
SubscribeResponse = _msg("SubscribeResponse")
Notification = _msg("Notification")
Update = _msg("Update")
Path = _msg("Path")  # noqa: F811 - gnmi.Path message class
PathElem = _msg("PathElem")
TypedValue = _msg("TypedValue")
UpdateResult = _msg("UpdateResult")
ModelData = _msg("ModelData")
Error = _msg("Error")

ENCODING = {v.name: v.number for v in POOL.FindEnumTypeByName("gnmi.Encoding").values}
SUB_LIST_MODE = {v.name: v.number for v in POOL.FindEnumTypeByName("gnmi.SubscriptionList.Mode").values}
SUB_MODE = {v.name: v.number for v in POOL.FindEnumTypeByName("gnmi.SubscriptionMode").values}
UPDATE_OP = {v.name: v.number for v in POOL.FindEnumTypeByName("gnmi.UpdateResult.Operation").values}
GET_DATA_TYPE = {v.name: v.number for v in POOL.FindEnumTypeByName("gnmi.GetRequest.DataType").values}
GNMI_VERSION = "0.10.0"
