# OctoPrint API compatibility
#
# Copyright (C) 2021 Nickolas Grigoriadis <nagrigoriadis@gmail.com>
#
# This file may be distributed under the terms of the GNU GPLv3 license.

from __future__ import annotations
import logging
import os
import pathlib
from ..common import RequestType, TransportType, KlippyState

# Annotation imports
from typing import (
    TYPE_CHECKING,
    Any,
    Dict,
    List,
)
if TYPE_CHECKING:
    from .klippy_connection import KlippyConnection
    from ..confighelper import ConfigHelper
    from ..common import WebRequest
    from .klippy_apis import KlippyAPI as APIComp
    from .file_manager.file_manager import FileManager
    from .job_queue import JobQueue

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
        self.server.register_endpoint(
            '/api/files', RequestType.GET, self._get_files,
            transports=TransportType.HTTP, wrap_result=False
        )
        self.server.register_endpoint(
            '/api/files/local', RequestType.GET, self._get_files,
            transports=TransportType.HTTP, wrap_result=False
        )
        self.server.register_endpoint(
            '/api/files/local/(?P<relative_path>.+)', RequestType.GET,
            self._get_file_details, transports=TransportType.HTTP,
            wrap_result=False
        )
        self.server.register_endpoint(
            '/api/files/local/(?P<relative_path>.+)', RequestType.DELETE,
            self._delete_file, transports=TransportType.HTTP, wrap_result=False
        )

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
        # TODO: head/tool/bed/chamber specific read/issue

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
        self.server.register_endpoint(
            '/api/files/local/(?P<relative_path>.+)', RequestType.POST,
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
            name = 'bed'
            if heater.startswith('extruder'):
                try:
                    tool_no = int(heater[8:])
                except ValueError:
                    tool_no = 0
                name = f'tool{tool_no}'
            elif heater != "heater_bed":
                continue
            temps[name] = {
                'actual': round(data.get('temperature', 0.), 2),
                'offset': 0,
                'target': data.get('target', 0.),
            }
        return temps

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
        return {
            'temperature': self.printer_temps(),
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
        if "moonraker" in web_request.get_endpoint():
            # Handle legacy moonraker specific endpoint
            root, filename = rel_path.strip("/").split("/", 1)
        else:
            # Handle standard OctoPrint endpoint
            root = "gcodes"
            filename = rel_path.strip("/")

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

    async def _get_files(self, web_request: WebRequest) -> Dict[str, Any]:
        """
        Get the list of files
        """
        recursive = web_request.get_boolean('recursive', True)
        fmgr: FileManager = self.server.lookup_component('file_manager')
        file_list = fmgr.get_file_list("gcodes", list_format=True)

        # Build tree structure if recursive is requested
        # Note: FileManager already returns a list of files with relative paths.
        # We need to construct the OctoPrint-style tree.

        files_tree: Dict[str, Any] = {}
        # Pre-populate the root
        files_tree[''] = {'children': {}, 'files': []}

        for file_info in file_list:
            path = file_info['path']
            parts = path.split('/')
            dirname = "/".join(parts[:-1])

            # Ensure directories exist in tree
            current_level = files_tree['']
            if dirname:
                dirs = dirname.split('/')
                parent_path = ""
                for d in dirs:
                    new_path = f"{parent_path}/{d}" if parent_path else d
                    if d not in current_level['children']:
                        current_level['children'][d] = {
                            'name': d,
                            'path': new_path,
                            'children': {},
                            'files': [],
                            'size': 0 # Directory size accumulation not strictly required but nice
                        }
                    current_level = current_level['children'][d]
                    parent_path = new_path

            # Format file entry
            entry = self._format_file_entry(file_info, web_request)
            current_level['files'].append(entry)

        # Helper to convert tree to list
        def tree_to_list(node: Dict[str, Any]) -> List[Dict[str, Any]]:
            result = []
            # Add subdirectories
            for dir_name, dir_node in node['children'].items():
                children = tree_to_list(dir_node)
                dir_entry = {
                    "name": dir_name,
                    "path": dir_node['path'],
                    "type": "folder",
                    "typePath": ["folder"],
                    "children": children,
                    "size": sum(c.get('size', 0) for c in children) + sum(f.get('size', 0) for f in dir_node['files']),
                    "date": None, # Could calculate max date
                    "origin": "local",
                    "refs": {
                        "resource": f"{web_request.get_endpoint()}/local/{dir_node['path']}"
                    }
                }
                result.append(dir_entry)
            # Add files
            result.extend(node['files'])
            # sort by name
            result.sort(key=lambda x: x['name'].lower())
            return result

        files = tree_to_list(files_tree[''])

        # If not recursive, we should technically flatten or only show root?
        # OctoPrint API says: "If not specified, defaults to false." which means only root.
        # But for compatibility, recursive=True is what matters most.
        # If recursive=False, we should only return top level items and no children for folders?
        if not recursive:
            # Re-filter top level only
            top_level = []
            for item in files:
                if item['type'] == 'folder':
                    item['children'] = []
                top_level.append(item)
            files = top_level

        # Calculate free space
        # FileManager doesn't expose free space easily in get_file_list but check logic
        free_space = 0
        try:
            path = fmgr.get_directory("gcodes")
            if path:
                usage = os.statvfs(path)
                free_space = usage.f_bavail * usage.f_frsize
        except Exception:
            pass

        return {
            "files": files,
            "free": free_space
        }

    def _format_file_entry(self, file_info: Dict[str, Any], web_request: WebRequest) -> Dict[str, Any]:
        path = file_info['path']
        filename = os.path.basename(path)
        fmgr: FileManager = self.server.lookup_component('file_manager')
        metadata = fmgr.get_file_metadata(path)

        # Construct refs
        # Assuming the request comes from the same host, we can use relative or absolute
        # OctoPrint usually returns absolute URLs.
        # web_request doesn't give us the full URL root easily.
        # We'll use absolute path from root of API.

        host_str = web_request.get_str('host', 'localhost')
        # Resource URL: /api/files/local/path/to/file
        resource_url = f"http://{host_str}/api/files/local/{path}"
        # Download URL: /server/files/gcodes/path/to/file
        download_url = f"http://{host_str}/server/files/gcodes/{path}"

        entry = {
            "name": filename,
            "path": path,
            "type": "machinecode",
            "typePath": ["machinecode", "gcode"],
            "hash": metadata.get('checksum', ""),
            "size": file_info.get('size', 0),
            "date": file_info.get('modified', 0),
            "origin": "local",
            "refs": {
                "resource": resource_url,
                "download": download_url
            },
            "gcodeAnalysis": {
                "estimatedPrintTime": metadata.get('estimated_time', None),
                "filament": {
                    "length": metadata.get('filament_total', None),
                    "volume": None # Not always available in Moonraker metadata
                }
            },
            "print": {
                "failure": 0,
                "success": 0,
                "last": {
                    "date": None,
                    "success": False
                }
            }
        }

        return entry

    async def _get_file_details(self, web_request: WebRequest) -> Dict[str, Any]:
        """
        Get details for a specific file
        """
        rel_path = web_request.get_str('relative_path')
        fmgr: FileManager = self.server.lookup_component('file_manager')

        # check if it exists
        if not fmgr.check_file_exists("gcodes", rel_path):
             raise self.server.error("File not found", 404)

        # Get info
        finfo = fmgr.get_path_info(pathlib.Path(fmgr.get_directory("gcodes")).joinpath(rel_path), "gcodes")
        finfo['path'] = rel_path

        return self._format_file_entry(finfo, web_request)

    async def _delete_file(self, web_request: WebRequest) -> None:
        """
        Delete a file
        """
        rel_path = web_request.get_str('relative_path')
        fmgr: FileManager = self.server.lookup_component('file_manager')

        try:
            await fmgr.delete_file(f"gcodes/{rel_path}")
        except self.server.error as e:
            # Map Moonraker errors to OctoPrint expectations if needed
            if e.status_code == 404:
                raise self.server.error("File not found", 404)
            raise e


def load_component(config: ConfigHelper) -> OctoPrintCompat:
    return OctoPrintCompat(config)
