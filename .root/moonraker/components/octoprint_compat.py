# OctoPrint API compatibility
#
# Copyright (C) 2021 Nickolas Grigoriadis <nagrigoriadis@gmail.com>
#
# This file may be distributed under the terms of the GNU GPLv3 license.

from __future__ import annotations
import logging
import time
from ..common import RequestType, TransportType, KlippyState

# Annotation imports
from typing import (
    TYPE_CHECKING,
    Any,
    Dict,
    List,
    Optional,
)
if TYPE_CHECKING:
    from .klippy_connection import KlippyConnection
    from ..confighelper import ConfigHelper
    from ..common import WebRequest
    from .klippy_apis import KlippyAPI as APIComp
    from .file_manager.file_manager import FileManager
    from .job_queue import JobQueue
    from .data_store import DataStore

OCTO_VERSION = '1.5.0'


class OctoPrintCompat:
    """
    Minimal implementation of the REST API as described here:
    https://docs.octoprint.org/en/master/api/index.html

    So that Cura OctoPrint plugin will function for:
    * Handshake
    * Upload gcode/ufp
    * Webcam config
    * Manual GCode submission
    * Heater temperatures
    """

    def __init__(self, config: ConfigHelper) -> None:
        self.server = config.get_server()
        self.software_version = self.server.get_app_args().get(
            'software_version')
        self.enable_ufp: bool = config.getboolean('enable_ufp', True)

        # Get webcam settings from config
        self.webcam: Dict[str, Any] = {
            'flipH': config.getboolean('flip_h', False),
            'flipV': config.getboolean('flip_v', False),
            'rotate90': config.getboolean('rotate_90', False),
            'streamUrl': config.get('stream_url', '/webcam/?action=stream'),
            'webcamEnabled': config.getboolean('webcam_enabled', True),
        }

        # Local variables
        self.klippy_apis: APIComp = self.server.lookup_component('klippy_apis')
        self.data_store: Optional[DataStore] = \
            self.server.lookup_component('data_store', None)
        self.heaters: Dict[str, Dict[str, Any]] = {}
        self.last_print_stats: Dict[str, Any] = {}

        # Register status update event
        self.server.register_event_handler(
            'server:klippy_ready', self._init)
        self.server.register_event_handler(
            'server:status_update', self._handle_status_update)

        # Version & Server information
        self.server.register_endpoint(
            '/api/version', RequestType.GET, self._get_version,
            transports=TransportType.HTTP, wrap_result=False
        )
        self.server.register_endpoint(
            '/api/server', RequestType.GET, self._get_server,
            transports=TransportType.HTTP, wrap_result=False
        )

        # Login, User & Settings
        self.server.register_endpoint(
            '/api/login', RequestType.POST, self._post_login_user,
            transports=TransportType.HTTP, wrap_result=False
        )
        self.server.register_endpoint(
            '/api/currentuser', RequestType.GET, self._post_login_user,
            transports=TransportType.HTTP, wrap_result=False
        )
        self.server.register_endpoint(
            '/api/settings', RequestType.GET, self._get_settings,
            transports=TransportType.HTTP, wrap_result=False
        )

        # File operations
        # Note that file upload is handled in file_manager.py
        # TODO: List/info/select/delete files

        # Job operations
        self.server.register_endpoint(
            '/api/job', RequestType.GET, self._get_job,
            transports=TransportType.HTTP, wrap_result=False
        )
        # TODO: start/cancel/restart/pause jobs

        # Printer operations
        self.server.register_endpoint(
            '/api/printer', RequestType.GET, self._get_printer,
            transports=TransportType.HTTP, wrap_result=False)
        self.server.register_endpoint(
            '/api/printer/command', RequestType.POST, self._post_command,
            transports=TransportType.HTTP, wrap_result=False
        )
        self.server.register_endpoint(
            '/api/printer/printhead', RequestType.POST, self._post_printhead,
            transports=TransportType.HTTP, wrap_result=False
        )
        self.server.register_endpoint(
            '/api/printer/tool', RequestType.GET, self._get_tool,
            transports=TransportType.HTTP, wrap_result=False
        )
        self.server.register_endpoint(
            '/api/printer/tool', RequestType.POST, self._post_tool,
            transports=TransportType.HTTP, wrap_result=False
        )
        self.server.register_endpoint(
            '/api/printer/bed', RequestType.GET, self._get_bed,
            transports=TransportType.HTTP, wrap_result=False
        )
        self.server.register_endpoint(
            '/api/printer/bed', RequestType.POST, self._post_bed,
            transports=TransportType.HTTP, wrap_result=False
        )
        self.server.register_endpoint(
            '/api/printer/chamber', RequestType.GET, self._get_chamber,
            transports=TransportType.HTTP, wrap_result=False
        )
        self.server.register_endpoint(
            '/api/printer/chamber', RequestType.POST, self._post_chamber,
            transports=TransportType.HTTP, wrap_result=False
        )

        # Printer profiles
        self.server.register_endpoint(
            '/api/printerprofiles', RequestType.GET, self._get_printerprofiles,
            transports=TransportType.HTTP, wrap_result=False
        )

        # Upload Handlers
        self.server.register_upload_handler(
            "/api/files/local", location_prefix="api/files/moonraker")
        self.server.register_endpoint(
            "/api/files/moonraker/(?P<relative_path>.+)", RequestType.POST,
            self._select_file, transports=TransportType.HTTP, wrap_result=False
        )

        # System
        # TODO: shutdown/reboot/restart operations

    async def _init(self) -> None:
        self.heaters = {}
        # Fetch heaters
        try:
            result: Dict[str, Any]
            sensors: List[str]
            result = await self.klippy_apis.query_objects({'heaters': None})
            sensors = result.get('heaters', {}).get('available_sensors', [])
        except self.server.error as e:
            logging.info(f'Error Configuring heaters: {e}')
            sensors = []
        # subscribe objects
        sub: Dict[str, Any] = {s: None for s in sensors}
        sub['print_stats'] = None
        result = await self.klippy_apis.subscribe_objects(sub)
        self.last_print_stats = result.get('print_stats', {})
        if sensors:
            self.heaters = {name: result.get(name, {}) for name in sensors}

    def _handle_status_update(self, status: Dict[str, Any]) -> None:
        if 'print_stats' in status:
            self.last_print_stats.update(status['print_stats'])
        for heater_name, data in self.heaters.items():
            if heater_name in status:
                data.update(status[heater_name])

    def printer_state(self) -> str:
        kconn: KlippyConnection = self.server.lookup_component("klippy_connection")
        klippy_state = kconn.state
        if not klippy_state.startup_complete():
            return 'Offline'
        elif klippy_state != KlippyState.READY:
            return 'Error'
        return {
            'standby': 'Operational',
            'printing': 'Printing',
            'paused': 'Paused',
            'complete': 'Operational'
        }.get(self.last_print_stats.get('state', 'standby'), 'Error')

    def printer_temps(self) -> Dict[str, Any]:
        temps: Dict[str, Any] = {}
        for heater, data in self.heaters.items():
            name = None
            if heater.startswith('extruder'):
                try:
                    tool_no = int(heater[8:])
                except ValueError:
                    tool_no = 0
                name = f'tool{tool_no}'
            elif heater == "heater_bed":
                name = "bed"
            elif heater == "chamber" or heater == "heater_generic chamber":
                name = "chamber"

            if name is not None:
                temps[name] = {
                    'actual': round(data.get('temperature', 0.), 2),
                    'offset': 0,
                    'target': data.get('target', 0.),
                }
        return temps

    def _get_temperature_history(self,
                                 keys: List[str],
                                 limit: Optional[int] = None
                                 ) -> List[Dict[str, Any]]:
        if self.data_store is None:
            return []

        # Pull data from DataStore
        # DataStore structure: store[sensor_name][field] = deque([...])
        # We need to reconstruct time series.
        # DataStore updates every 1s.

        # Map keys (tool0, bed, etc.) back to sensor names
        reverse_map = {}
        for heater, data in self.heaters.items():
            name = None
            if heater.startswith('extruder'):
                try:
                    tool_no = int(heater[8:])
                except ValueError:
                    tool_no = 0
                name = f'tool{tool_no}'
            elif heater == "heater_bed":
                name = "bed"
            elif heater == "chamber" or heater == "heater_generic chamber":
                name = "chamber"

            if name and name in keys:
                reverse_map[name] = heater

        # Find the shortest length of history available among requested keys
        # to align them.
        ds = self.data_store.temperature_store
        min_len = 0
        first = True

        valid_sensors = []
        for name, heater in reverse_map.items():
            if heater in ds:
                valid_sensors.append((name, heater))
                l = len(ds[heater].get('temperature', []))
                if first:
                    min_len = l
                    first = False
                else:
                    min_len = min(min_len, l)

        if not valid_sensors:
            return []

        if limit is not None:
            min_len = min(min_len, limit)

        history = []
        current_time = int(time.time())

        # Build history working backwards
        # DataStore is a deque, so index -1 is latest.

        for i in range(min_len):
            idx = -1 - i
            # Estimate timestamp: current_time - i (assuming 1s interval)
            ts = current_time - i

            entry = {'time': ts}
            for name, heater in valid_sensors:
                s_data = ds[heater]
                # Safely get value
                try:
                    actual = s_data['temperature'][idx]
                    target = s_data['target'][idx]
                except IndexError:
                    actual = 0.0
                    target = 0.0

                entry[name] = {
                    'actual': actual if actual is not None else 0.0,
                    'target': target if target is not None else 0.0
                }
            history.append(entry)

        return history

    async def _get_version(self,
                           web_request: WebRequest
                           ) -> Dict[str, str]:
        """
        Version information
        """
        return {
            'server': OCTO_VERSION,
            'api': '0.1',
            'text': f'OctoPrint (Moonraker {self.software_version})',
        }

    async def _get_server(self,
                          web_request: WebRequest
                          ) -> Dict[str, Any]:
        """
        Server status
        """
        kconn: KlippyConnection = self.server.lookup_component("klippy_connection")
        klippy_state = kconn.state
        return {
            'server': OCTO_VERSION,
            'safemode': None if klippy_state == KlippyState.READY else 'settings'
        }

    async def _post_login_user(self,
                               web_request: WebRequest
                               ) -> Dict[str, Any]:
        """
        Confirm session login.

        Since we only support apikey auth, do nothing.
        Report hardcoded user called _api
        """
        return {
            '_is_external_client': False,
            '_login_mechanism': 'apikey',
            'name': '_api',
            'active': True,
            'user': True,
            'admin': True,
            'apikey': None,
            'permissions': [],
            'groups': ['admins', 'users'],
        }

    async def _get_settings(self,
                            web_request: WebRequest
                            ) -> Dict[str, Any]:
        """
        Used to parse OctoPrint capabilities
        """
        settings = {
            'plugins': {},
            'feature': {
                'sdSupport': False,
                'temperatureGraph': False
            },
            'webcam': self.webcam,
        }
        if self.enable_ufp:
            settings['plugins'] = {
                'UltimakerFormatPackage': {
                    'align_inline_thumbnail': False,
                    'inline_thumbnail': False,
                    'inline_thumbnail_align_value': 'left',
                    'inline_thumbnail_scale_value': '50',
                    'installed': True,
                    'installed_version': '0.2.2',
                    'scale_inline_thumbnail': False,
                    'state_panel_thumbnail': True,
                },
            }
        return settings

    async def _get_job(self,
                       web_request: WebRequest
                       ) -> Dict[str, Any]:
        """
        Get current job status
        """
        return {
            'job': {
                'file': {'name': None},
                'estimatedPrintTime': None,
                'filament': {'length': None},
                'user': None,
            },
            'progress': {
                'completion': None,
                'filepos': None,
                'printTime': None,
                'printTimeLeft': None,
                'printTimeOrigin': None,
            },
            'state': self.printer_state()
        }

    async def _get_printer(self,
                           web_request: WebRequest
                           ) -> Dict[str, Any]:
        """
        Get Printer status
        """
        state = self.printer_state()
        history_req = web_request.get_boolean("history", False)
        temps = self.printer_temps()

        if history_req:
            limit = web_request.get_int("limit", None)
            exclude = web_request.get_list("exclude", [])
            # Keys to fetch: all available in temps, filtering out excluded
            # OctoPrint exclude param: "temperature,sd,state"
            # If temperature is excluded, we shouldn't even be here for history?
            # But the history is part of temperature object.

            # For simplicity, we fetch history for all known tools/bed/chamber
            keys = list(temps.keys())
            temps['history'] = self._get_temperature_history(keys, limit)

        return {
            'temperature': temps,
            'state': {
                'text': state,
                'flags': {
                    'operational': state not in ['Error', 'Offline'],
                    'paused': state == 'Paused',
                    'printing': state == 'Printing',
                    'cancelling': state == 'Cancelling',
                    'pausing': False,
                    'error': state == 'Error',
                    'ready': state == 'Operational',
                    'closedOrError': state in ['Error', 'Offline'],
                },
            },
        }

    async def _post_command(self,
                            web_request: WebRequest
                            ) -> Dict:
        """
        Request to run some gcode command
        """
        commands: List[str] = web_request.get('commands', [])
        for command in commands:
            logging.info(f'Executing GCode: {command}')
            try:
                await self.klippy_apis.run_gcode(command)
            except self.server.error:
                msg = f"Error executing GCode {command}"
                logging.exception(msg)

        return {}

    async def _post_printhead(self, web_request: WebRequest) -> None:
        command = web_request.get_str('command')
        gcodes = []
        if command == "jog":
            x = web_request.get_float('x', None)
            y = web_request.get_float('y', None)
            z = web_request.get_float('z', None)
            absolute = web_request.get_boolean('absolute', False)
            speed = web_request.get_int('speed', None) # mm/min

            move_cmd = []
            if x is not None: move_cmd.append(f"X{x}")
            if y is not None: move_cmd.append(f"Y{y}")
            if z is not None: move_cmd.append(f"Z{z}")
            if speed is not None: move_cmd.append(f"F{speed}")

            if move_cmd:
                gcodes.append("SAVE_GCODE_STATE NAME=OCTO_JOG_STATE")
                gcodes.append("G90" if absolute else "G91")
                gcodes.append(f"G1 {' '.join(move_cmd)}")
                gcodes.append("RESTORE_GCODE_STATE NAME=OCTO_JOG_STATE")

        elif command == "home":
            axes = web_request.get_list('axes', [])
            # If axes is empty or invalid, G28 homes all.
            # OctoPrint usually sends ["x", "y"]
            axis_str = ""
            if axes:
                valid_axes = [a.upper() for a in axes if a.lower() in "xyz"]
                axis_str = " " + " ".join(valid_axes)
            gcodes.append(f"G28{axis_str}")

        elif command == "feedrate":
            factor = web_request.get_float('factor')
            # Factor can be 50-200 (int) or 0.5-2.0 (float).
            # M220 expects percentage.
            if factor < 3.0: # assume float representation
                factor = factor * 100
            gcodes.append(f"M220 S{int(factor)}")

        else:
            raise self.server.error(f"Unsupported command: {command}", 400)

        if gcodes:
            await self.klippy_apis.run_gcode("\n".join(gcodes))

    async def _get_tool(self, web_request: WebRequest) -> Dict[str, Any]:
        temps = self.printer_temps()
        # Filter only tools
        tool_temps = {k: v for k, v in temps.items() if k.startswith("tool")}

        history_req = web_request.get_boolean("history", False)
        if history_req:
            limit = web_request.get_int("limit", None)
            keys = list(tool_temps.keys())
            tool_temps['history'] = self._get_temperature_history(keys, limit)

        return tool_temps

    async def _post_tool(self, web_request: WebRequest) -> None:
        command = web_request.get_str('command')
        gcodes = []

        if command == "target":
            targets = web_request.get_dict("targets")
            for tool, temp in targets.items():
                if tool.startswith("tool"):
                    try:
                        idx = int(tool[4:])
                    except ValueError:
                        idx = 0
                    gcodes.append(f"M104 T{idx} S{temp}")

        elif command == "select":
            tool = web_request.get_str("tool")
            if tool.startswith("tool"):
                try:
                    idx = int(tool[4:])
                except ValueError:
                    idx = 0
                gcodes.append(f"T{idx}")

        elif command == "extrude":
            amount = web_request.get_float("amount")
            speed = web_request.get_int("speed", None) # mm/min

            # Use M83 for relative extrusion safety
            gcodes.append("SAVE_GCODE_STATE NAME=OCTO_EXTRUDE_STATE")
            gcodes.append("M83")
            cmd = f"G1 E{amount}"
            if speed:
                cmd += f" F{speed}"
            gcodes.append(cmd)
            gcodes.append("RESTORE_GCODE_STATE NAME=OCTO_EXTRUDE_STATE")

        elif command == "flowrate":
            factor = web_request.get_float("factor")
            if factor < 3.0:
                factor = factor * 100
            gcodes.append(f"M221 S{int(factor)}")

        elif command == "offset":
            # Not supported via standard GCode easily without affecting persistent storage or using macros
            pass

        else:
            raise self.server.error(f"Unsupported command: {command}", 400)

        if gcodes:
            await self.klippy_apis.run_gcode("\n".join(gcodes))

    async def _get_bed(self, web_request: WebRequest) -> Dict[str, Any]:
        temps = self.printer_temps()
        if 'bed' not in temps:
             # OctoPrint returns 409 if no bed, but we return 200 with empty?
             # OctoPrint documentation says 409 Conflict if no bed.
             # Moonraker usually raises error for Conflict.
             raise self.server.error("No heated bed", 409)

        bed_temps = {'bed': temps['bed']}

        history_req = web_request.get_boolean("history", False)
        if history_req:
            limit = web_request.get_int("limit", None)
            bed_temps['history'] = self._get_temperature_history(['bed'], limit)

        return bed_temps

    async def _post_bed(self, web_request: WebRequest) -> None:
        command = web_request.get_str('command')
        gcodes = []

        # Check if bed exists
        if 'heater_bed' not in self.heaters:
             raise self.server.error("No heated bed", 409)

        if command == "target":
            target = web_request.get_float("target")
            gcodes.append(f"M140 S{target}")

        elif command == "offset":
            pass

        else:
             raise self.server.error(f"Unsupported command: {command}", 400)

        if gcodes:
            await self.klippy_apis.run_gcode("\n".join(gcodes))

    async def _get_chamber(self, web_request: WebRequest) -> Dict[str, Any]:
        temps = self.printer_temps()
        if 'chamber' not in temps:
             raise self.server.error("No heated chamber", 409)

        chamber_temps = {'chamber': temps['chamber']}

        history_req = web_request.get_boolean("history", False)
        if history_req:
            limit = web_request.get_int("limit", None)
            chamber_temps['history'] = self._get_temperature_history(['chamber'], limit)

        return chamber_temps

    async def _post_chamber(self, web_request: WebRequest) -> None:
        command = web_request.get_str('command')
        gcodes = []

        if 'chamber' not in self.heaters and 'heater_generic chamber' not in self.heaters:
             raise self.server.error("No heated chamber", 409)

        if command == "target":
            target = web_request.get_float("target")
            gcodes.append(f"M141 S{target}")

        elif command == "offset":
            pass

        else:
             raise self.server.error(f"Unsupported command: {command}", 400)

        if gcodes:
            await self.klippy_apis.run_gcode("\n".join(gcodes))

    async def _get_printerprofiles(self,
                                   web_request: WebRequest
                                   ) -> Dict[str, Any]:
        """
        Get Printer profiles
        """
        return {
            'profiles': {
                '_default': {
                    'id': '_default',
                    'name': 'Default',
                    'color': 'default',
                    'model': 'Default',
                    'default': True,
                    'current': True,
                    'heatedBed': 'heater_bed' in self.heaters,
                    'heatedChamber': 'chamber' in self.heaters,
                    'axes': {
                        'x': {
                            'speed': 6000.,
                            'inverted': False
                        },
                        'y': {
                            'speed': 6000.,
                            'inverted': False
                        },
                        'z': {
                            'speed': 6000.,
                            'inverted': False
                        },
                        'e': {
                            'speed': 300.,
                            'inverted': False
                        }
                    }
                }
            }
        }

    async def _select_file(self,
                           web_request: WebRequest
                           ) -> None:
        command: str = web_request.get_str('command')
        rel_path: str = web_request.get_str('relative_path')
        root, filename = rel_path.strip("/").split("/", 1)
        fmgr: FileManager = self.server.lookup_component('file_manager')
        if command == "select":
            start_print: bool = web_request.get_boolean('print', False)
            if not start_print:
                # No-op, selecting a file has no meaning in Moonraker
                return
            if root != "gcodes":
                raise self.server.error(
                    "File must be located in the 'gcodes' root", 400)
            if not fmgr.check_file_exists(root, filename):
                raise self.server.error("File does not exist")
            try:
                ret = await self.klippy_apis.query_objects(
                    {'print_stats': None})
                pstate: str = ret['print_stats']['state']
            except self.server.error:
                pstate = "not_avail"
            started: bool = False
            user = web_request.get_current_user()
            if pstate not in ["printing", "paused", "not_avail"]:
                try:
                    await self.klippy_apis.start_print(filename, user=user)
                except self.server.error:
                    started = False
                else:
                    logging.debug(f"Job '{filename}' started via OctoPrint API")
                    started = True
            if not started:
                if fmgr.upload_queue_enabled():
                    job_queue: JobQueue = self.server.lookup_component(
                        'job_queue')
                    await job_queue.queue_job(filename, check_exists=False, user=user)
                    logging.debug(f"Job '{filename}' queued via OctoPrint API")
                else:
                    raise self.server.error("Conflict", 409)
        else:
            raise self.server.error(f"Unsupported Command: {command}")


def load_component(config: ConfigHelper) -> OctoPrintCompat:
    return OctoPrintCompat(config)
