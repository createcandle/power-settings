"""Power Settings API handler."""

# list read-only mounts
# grep "[[:space:]]ro[[:space:],]" /proc/mounts 

# Even simpler, this returns 'ro' or 'rw' depending on the overlay state
# cat /proc/mounts | grep /ro | awk '{print substr($4,1,2)}'

import os
import re
import sys
sys.path.append(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'lib'))
import json
import time
import base64
import shutil
import datetime
import threading
import urllib.request
import functools
import subprocess
import shlex

from .utils import *

#import requests

try:
    import chardet
except Exception as ex:
    chardet = None
    print("failed to import chardet library: " + str(ex))

try:
    import pyedid
    #from pyedid.edid import Edid
    #from pyedid.helpers.edid_helper import EdidHelper
    #from pyedid.helpers.registry import Registry
except Exception as ex:
    print("failed to import pyedid library: " + str(ex))


try:
    from gateway_addon import APIHandler, APIResponse, Database
    #print("successfully loaded APIHandler and APIResponse from gateway_addon")
except:
    print("Import APIHandler and APIResponse from gateway_addon failed. Your controller is much too old")

print = functools.partial(print, flush=True)


_TIMEOUT = 3

_CONFIG_PATHS = [
    os.path.join(os.path.expanduser('~'), '.webthings', 'config'),
]

if 'WEBTHINGS_HOME' in os.environ:
    _CONFIG_PATHS.insert(0, os.path.join(os.environ['WEBTHINGS_HOME'], 'config'))



class PowerSettingsAPIHandler(APIHandler):
    """Power settings API handler."""

    def __init__(self, verbose=False):
        """Initialize the object."""
        #print("INSIDE API HANDLER INIT")
        
        self.addon_id = "power-settings"
        self.DEBUG = False
        self.running = True
        
        
        
        """
        try:
            manifest_fname = os.path.join(
                os.path.dirname(__file__),
                '..',
                'manifest.json'
            )            
            #self.adapter = adapter
            #print("ext: self.adapter = " + str(self.adapter))

            with open(manifest_fname, 'rt') as f:
                manifest = json.load(f)
                self.addon_id = manifest['id']
        except Exception as e:
            print("ERROR, Failed load manifest.json: " + str(e))
        """
        
        self.second_wifi_interface = None
        self.show_hotspot_password = False
        
        
        try:
            APIHandler.__init__(self, self.addon_id) # manifest['id']
            
        except Exception as ex:
            print('\nPower settings: caught error adding api handler to manager_proxy: ' + str(ex))
        
        #self.home_path = '/home/pi'
        self.home_path = os.path.expanduser("~")
        if not isinstance(self.home_path,str):
            self.home_path = '/home/pi'
        elif len(self.home_path) < 2:
            self.home_path = '/home/pi'

        if self.DEBUG:
            print("self.home_path: ", self.home_path)

        #print("\n\n\n")
        try:
            if self.DEBUG:
                print("self.user_profile: ", self.user_profile)
        except:
            print("\n\nERROR, no self.user_profile?\n\n")
            self.user_profile = {}
            self.user_profile['baseDir'] = self.home_path + '/.webthings'
            self.user_profile['addonsDir'] = self.home_path + '/.webthings/addons'
            self.user_profile['dataDir'] = self.home_path + '/.webthings/data'
        
        
        self.boot_path = '/boot'
        if os.path.exists('/boot/firmware'):
            self.boot_path = '/boot/firmware'
        
        self.config_txt_path = self.boot_path + '/config.txt'
        self.config_txt_backup_path = self.boot_path + '/backup_of_config.txt'

        self.mouse_pointer_enabled = True
        if os.path.exists(self.boot_path + '/candle_hide_mouse_pointer.txt'):
            self.mouse_pointer_enabled = False

        self.kiosk_enabled = True
        if os.path.exists(self.boot_path + '/candle_kiosk_disabled.txt'):
            self.kiosk_enabled = False


        clean_up_backup_command = r"/.webthings/data -maxdepth 1 -type d -exec sh -c 'rm $1/candle_backuped.txt' _ {} \; 2> /dev/null"
        clean_up_backup_command = "find " + str(self.home_path) + clean_up_backup_command
        run_command(clean_up_backup_command)

        self.addon_dir = os.path.join(str(self.user_profile['addonsDir']), self.addon_id)
        self.data_dir = os.path.join(str(self.user_profile['dataDir']), self.addon_id)
        # baseDir is another useful option in user_profile
        
        
        self.mosquitto_conf_file_path = os.path.join(str(self.user_profile['baseDir']), 'etc','mosquitto','mosquitto.conf')
        self.late_sh_path = os.path.join(str(self.user_profile['baseDir']).replace('/.webthings',''), 'candle','late.sh')
        self.ssl_certificate_file_path = os.path.join(str(self.user_profile['baseDir']), 'ssl','certificate.pem')
        #print("self.late_sh_path: ", self.late_sh_path)
        self.display_manufacturers_csv_path = os.path.join(self.addon_dir, 'display_manufacturers.csv')
        
        self.persistence_file_path = os.path.join(self.data_dir, 'persistence.json')
        
        #print(dir(pyedid.helpers))
        
        
        # or loading from local csv file
        #self.edid_registry = pyedid.helpers.registry.from_csv(self.display_manufacturers_csv_path)
        
        self.pipewire_data = {'sinks':{},'sources':{},'default_audio_sink_name':None,'default_audio_sink_nice_name':None,'default_audio_sink_id':None,'default_audio_source_name':None,'default_audio_source_nice_name':None,'default_audio_source_id':None}
        self.pipewire_enabled = False
        self.busy_testing_microphone = False

        self.just_updated_via_recovery = False
        self.update_via_recovery_aborted = False
        self.update_via_recovery_interupted = False
        
        self.previous_lsusb = ''
        self.get_throttled = '0x0';
        self.first_run = False

        # Get persistent data
        self.persistent_data = {}
        self.persistent_changed = False
        try:
            if os.path.isfile(self.persistence_file_path):
                with open(self.persistence_file_path) as f:
                    self.persistent_data = json.load(f)
                    if self.DEBUG:
                        print('power-settings debug: self.persistent_data loaded from file: ' + str(self.persistent_data))
            else:
                self.first_run = True
                os.system('echo "Candle: power settings: first run" | sudo tee -a /dev/kmsg')
                #if os.path.isdir('/home/pi/.webthings'):
                #    os.system('touch /home/pi/.webthings/power_settings_first_run_done.txt')
                self.persistent_changed = True
        except Exception as ex:
            print("ERROR: Could not load persistent data (if you just installed the add-on then this is normal): " + str(ex))
            
        
        # display power management preference
        if not 'display1_power' in self.persistent_data:
            self.persistent_data['display1_power'] = False
            self.persistent_changed = True
        if not 'display2_power' in self.persistent_data:
            self.persistent_data['display2_power'] = False
            self.persistent_changed = True
            
            
        if not 'selected_respeaker_type' in self.persistent_data:
            self.persistent_data['selected_respeaker_type'] = None
            self.persistent_changed = True
        
        if not 'config_txt_lines' in self.persistent_data:
            self.persistent_data['config_txt_lines'] = {}
            self.persistent_changed = True
            
        #if not 'show_hotspot_password' in self.persistent_data:
        #    self.persistent_data['show_hotspot_password'] = True
        #    self.persistent_changed = True
        
        if not 'usb_gadget_mode_auto_connect' in self.persistent_data:
            self.persistent_data['usb_gadget_mode_auto_connect'] = False
            self.persistent_changed = True
        
        
        # Addon backups
        self.start_timestamp = int(time.time())
        self.created_addon_backups = False

        
        
        # MQTT
        self.allow_anonymous_mqtt = False
        
        
        


        
        

        self.bits = 64
        try:
            bits_check = run_command('getconf LONG_BIT')
            self.bits = int(bits_check)
        except Exception as ex:
            print("error getting bits of system: " + str(ex))
        
        self.bits_extension = ""
        if self.bits == 64:
            self.bits_extension = "64"
        
        
        self.device_model = 'unknown'
        self.device_kernel = 'unknown'
        self.device_linux = 'unknown'
        
        #self.device_model = run_command("tr -d '\0' < /proc/device-tree/model")
        if os.path.isdir('/proc'):
            self.device_model = run_command("cat /proc/device-tree/model")
            self.device_kernel = run_command("uname -r")
            self.device_linux = run_command("lsb_release -a | grep Description")
            self.device_linux = self.device_linux.replace('Description:	', '')
        
        self.device_sd_card_size = None
        if os.path.exists('/dev/mmcblk0'):
            #self.device_sd_card_size = int(run_command("sudo blockdev --getsize64 /dev/mmcblk0"))
            self.device_sd_card_size = int(run_command("lsblk -b --output SIZE -n -d /dev/mmcblk0"))
            
        
        self.last_kiosk_ping_time = 0

        self.recovery_partition_exists = False
        self.allow_update_via_recovery = False # will be set to True if a number of conditions are met. Allows for the new partition replace upgrade system.
        
        
        # Backup
        self.backup_more = False # May be set to true in the UI, in which case logs and photos are also backuped
        self.backup_logs_failed = False
        self.backup_photos_failed = False
        self.uploads_dir_path = os.path.join(str(self.user_profile['baseDir']), 'uploads')
        self.photos_dir_path = os.path.join(str(self.user_profile['dataDir']),'photo-frame','photos')
        self.addon_backups = []
        self.photo_frame_installed = False
        self.photos_size = 0
        self.log_size = 0
        self.uploads_size = 0
        if os.path.isdir(self.photos_dir_path):
            self.photo_frame_installed = True
        
        self.is_mac = False
        # Ugly fix for issue with Candle 2.0.2.
        if sys.platform == 'darwin':
            print("RUNNING ON MAC OS")
            self.is_mac = True
        else:
            os.system('sudo chown -R pi:pi ' + str(self.user_profile['dataDir']))
            
        #print("get_hdmi_port_resolution: " + str( self.get_hdmi_port_resolution('HDMI-1') ))
            
            
        self.edid_test_hex = (
            '00ffffffffffff000469982401010101'
            '1e1b01031e351e78ea9265a655559f28'
            '0d5054bfef00714f818081409500a940'
            'b300d1c00101023a801871382d40582c'
            '4500132b2100001e000000fd00324c1e'
            '5311000a202020202020000000fc0056'
            '533234380a20202020202020000000ff'
            '0048374c4d51533132323136310a0000'
        )
        
        
        #edid = pyedid.parse_edid(edid_hex)

        
        

        # Bootup actions
        #self.early_actions_file_path = self.boot_path + '/bootup_actions_early.sh' # run before the gateway starts
        self.actions_file_path = self.boot_path + '/bootup_actions.sh' # run before the gateway starts
        self.post_actions_file_path = self.boot_path + '/post_bootup_actions.sh' # run 'after' the gateway starts
        
        self.system_update_error_detected = False
        
        # Candle will boot into safe mode if this file exists
        self.safe_mode_is_active = False
        self.safe_mode_path = os.path.join(self.boot_path,'candle_safe_mode.txt')
        if os.path.exists(self.safe_mode_path):
            self.safe_mode_is_active = True
            print("removing safe mode file")
            os.system('sudo rm ' + str(self.safe_mode_path))
        
        self.ran_out_of_memory = False
        self.ran_out_of_memory_path = os.path.join(self.boot_path,'candle_ran_out_of_memory.txt')
        if os.path.exists(self.ran_out_of_memory_path):
            self.ran_out_of_memory = True
            print("removing candle_ran_out_of_memory.txt file")
            os.system('sudo rm ' + str(self.ran_out_of_memory_path))
        
        
        self.ssh_state = os.path.isfile(str(self.boot_path) + '/candle_ssh.txt')
        
        # Factory reset
        self.keep_z2m_file_path = self.boot_path + '/keep_z2m.txt'
        self.keep_bluetooth_file_path = self.boot_path + '/keep_bluetooth.txt'
        self.keep_matter_file_path = self.boot_path + '/keep_matter.txt'
        self.candle_zero_fill_file_path = self.boot_path + '/candle_zero_fill.txt'

        self.factory_reset_script_path = os.path.join(self.addon_dir, "factory_reset.sh") 
        self.manual_update_script_path = os.path.join(self.addon_dir, "manual_update.sh") 
        
        self.audio_test_index = 0
        self.audio_test1_path = os.path.join(self.addon_dir, "audio", "test1.wav")
        self.audio_test2_path = os.path.join(self.addon_dir, "audio", "test2.wav")
        
        self.system_update_script_path = os.path.join(self.data_dir, "create_latest_candle.sh") 
        self.live_system_update_script_path = os.path.join(self.data_dir, "live_system_update.sh") # deprecated
        
        # Backup addon dir paths
        self.backup_download_dir = os.path.join(self.addon_dir, "backup")
        self.restore_backup_script_path = os.path.join(self.addon_dir, "restore_backup.sh") 
        
        # Backup data dir paths
        self.backup_dir = os.path.join(self.data_dir, "backup") 
        self.backup_file_path = os.path.join(self.backup_dir, "candle_backup.tar")
        
        self.safe_mode_addons_dir = self.home_path + '/safe_mode'
        self.addon_backups_dir = os.path.join(str(self.user_profile['baseDir']), 'backups','addons')
        
        # Backup data logs path
        self.log_db_file_path = os.path.join(str(self.user_profile['baseDir']), 'log','logs.sqlite3')
        self.log_meta_file_path = os.path.join(self.data_dir, "logs_meta.sqlite3")
        
        # Main database file path
        self.db_file_path = os.path.join(str(self.user_profile['baseDir']), 'config','db.sqlite3')
        
        # Restore
        self.restore_file_path = os.path.join(self.data_dir, "candle_restore.tar")
        
        # Candle version file path
        self.version_file_path = self.boot_path + '/candle_version.txt'
        self.original_version_file_path = self.boot_path + '/candle_original_version.txt'
        
        # Matter adapter path
        self.candleappstore_path = os.path.join(str(self.user_profile['addonsDir']), 'candleappstore')
        self.matter_adapter_path = os.path.join(str(self.user_profile['addonsDir']), 'matter-adapter')
        
        # Respeaker check file path
        self.detected_respeaker_type = None
        self.respeaker_check_file_path = os.path.join(str(os.path.expanduser("~")), 'candle','respeaker_check.sh')
        if os.path.isfile(self.respeaker_check_file_path):
            respeaker_check_output = run_command(self.respeaker_check_file_path)
            #print("respeaker_check_output: ", respeaker_check_output)
            if isinstance(respeaker_check_output,str):
                if 'found 2mic' in respeaker_check_output:
                    self.detected_respeaker_type = '2mic'
                elif 'found 4mic' in respeaker_check_output:
                    self.detected_respeaker_type = '4mic'
                elif 'found 6mic' in respeaker_check_output:
                    self.detected_respeaker_type = '6mic'
        #else:
        #    print("error, could not find respeaker_check path: ", self.respeaker_check_file_path)
        
        try:
            if self.detected_respeaker_type == None:
                #print("No respeaker hat detected")
                if 'config_txt_lines' in self.persistent_data and 'respeaker' in self.persistent_data['config_txt_lines']:
                    #print("removing respeaker from config_txt_lines")
                    del self.persistent_data['config_txt_lines']['respeaker']
                    self.persistent_changed = True
                
                if os.path.isfile(self.config_txt_path):
                    #print("config.txt exists")
                    initial_config_txt = str(run_command('cat ' + str(self.config_txt_path)))
                    #print("initial_config_txt: ", initial_config_txt)
                    if 'respeaker' in initial_config_txt:
                        self.update_config_txt()
                
        except Exception as ex:
            print("caught error checking if respeaker kernel drivers should still be loaded: ", ex)
        
        
        
        
        # Hardware clock
        self.hardware_clock_detected = False
        self.do_not_use_hardware_clock = False
        self.hardware_clock_file_path = self.boot_path + '/candle_hardware_clock.txt'
        
        # Printers
        self.connected_printers = {}
        self.printing_allowed = False
        if not os.path.exists(self.boot_path + '/candle_disable_printing.txt'):
            self.printing_allowed = True
        self.has_cups = False
        if os.path.exists('/etc/cups'):
            self.has_cups = True
        
        
        # USB Gadget mode
        
        self.usb_gadget_mode_enabled = False
        self.usb_gadget_mode_info = str(run_command('sudo rpi-usb-gadget status')).replace('\x1b[33m','').replace('\x1b[0m','').rstrip()
        
        
        # Display
        self.display1_rotation = 0
        self.display2_rotation = 0
        self.rotate_display_path = self.boot_path + '/rotate180.txt'
        if os.path.exists(self.rotate_display_path):
            self.display1_rotation = 180
            self.display2_rotation = 180
        
        self.display_port1_name = None #'HDMI-1'
        self.display_port2_name = None #'HDMI-2'
        self.display1_name = 'Display 1'
        self.display2_name = 'Display 2'
        self.display1_details = ''
        self.display2_details = ''
        self.display1_available = False
        self.display2_available = False
        self.display1_width = 0
        self.display1_height = 0
        self.display2_width = 0
        self.display2_height = 0
        self.display1_power = False
        self.display2_power = False
        self.display_standby_delay = 900 # 900 seconds, 15 minutes
        
        self.edid_available = False
        self.edid_available_output = run_command('which edid-decode')
        if str(self.edid_available_output).startswith('/'):
            self.edid_available = True
        
        self.rpi_display_backlight = False
        if os.path.exists('/proc/device-tree/rpi_display_backlight'):
            self.rpi_display_backlight = True
        
        self.rpi_display_rotation = 0
        
        self.touchscreen_detected = False
        self.detect_touchscreen()
        
        
        try:
            if os.path.isdir('/sys'):
                # get HDMI port names
                display_port_names = run_command("DISPLAY=:0 xrandr | grep 'connected' | cut -d' ' -f1")
                if self.DEBUG:
                    print("power-settings debug: display_port_names: \n" + str(display_port_names))

                display_port_names = str(display_port_names).splitlines()
        
                if len(display_port_names) > 0:
                    if len(str(display_port_names[0])) > 2:
                        self.display_port1_name = str(display_port_names[0])
                        [ self.display1_width, self.display1_height ] = self.get_hdmi_port_resolution(self.display_port1_name)
                        if self.DEBUG:
                            print("power-settings debug: self.display1_width: " + str(self.display1_width))
            
                
                    if len(display_port_names) > 1:
                        if len(str(display_port_names[1])) > 2:
                            self.display_port2_name = str(display_port_names[1])
                            [ self.display2_width, self.display2_height ] = self.get_hdmi_port_resolution(self.display_port2_name)
                            if self.DEBUG:
                                print("self.display2_width: " + str(self.display2_width))
                    else:
                        self.display_port2_name = None
                else:
                    self.display_port1_name = None
                    self.display_port2_name = None
            
                if self.DEBUG:
                    print("power-settings debug: self.display_port1_name: " + str(self.display_port1_name))
                    print("power-settings debug: self.display_port2_name: " + str(self.display_port2_name))
                
                self.find_display_rotation()

                display_resolution_key1 = 'display_resolution_' + str(self.display_port1_name)
                display_resolution_key2 = 'display_resolution_' + str(self.display_port2_name)
                
                if self.display_port1_name != None and display_resolution_key1 in self.persistent_data and str(self.persistent_data[display_resolution_key1]) != 'default':
                    self.set_display_resolutions()
                
                elif self.display_port2_name != None and display_resolution_key2 in self.persistent_data and str(self.persistent_data[display_resolution_key2]) != 'default':
                    self.set_display_resolutions()
            
        except Exception as ex:
            print("Error getting initial display data: " + str(ex))
            
        
        # Attached devices (USB)
        self.attached_devices = []
            
        # Attached cameras
        self.attached_cameras = []
        
        # Low voltage
        self.low_voltage = False
        self.disk_errors = 0
        
        
        # Recovery partition
        #self.recovery_not_supported = None
        self.recovery_version = 0
        self.alt_candle_version = 0
        self.recovery_partition_bits = 32
        self.latest_recovery_version = 2
        self.busy_updating_recovery = 0  # higher values indicate steps in the process. 5 is a likely successful upgrade.
        self.updating_recovery_failed = False
        self.should_start_recovery_update = False
        
        self.recovery_partition_mount_point = os.path.join(str(self.user_profile['dataDir']), self.addon_id,'recoverypart')
        
        if not os.path.exists(self.recovery_partition_mount_point):
            os.system('mkdir -p ' + str(self.recovery_partition_mount_point))
        
        self.just_updated_via_recovery = False
        if os.path.exists(self.boot_path + '/candle_update_via_recovery_done.txt'):
            self.just_updated_via_recovery = True
            os.system("sudo rm " + str(self.boot_path) + "/candle_update_via_recovery_done.txt")
        
        self.update_via_recovery_aborted = False
        if os.path.exists(self.boot_path + '/candle_update_via_recovery_aborted.txt'):
            self.update_via_recovery_aborted = True
            os.system("sudo rm " + str(self.boot_path) + "/candle_update_via_recovery_aborted.txt")
        
        self.update_via_recovery_interupted = False
        if os.path.exists(self.boot_path + '/candle_update_via_recovery_interupted.txt'):
            self.update_via_recovery_interupted = True
            os.system("sudo rm " + str(self.boot_path) + "/candle_update_via_recovery_interupted.txt")
        
        
        # Memory and disk space
        self.user_partition_free_disk_space = 0
        self.unused_volume_space = None
        self.total_memory = 0
        
        
        # User partition expansion
        self.user_partition_expanded = True
        self.user_partition_expansion_failed = False
        #if os.path.exists(self.boot_path + '/candle_user_partition_expanded.txt'):
        #    self.user_partition_expanded = True
        
        # System updates
        self.bootup_actions_failed = False
        self.live_update_attempted = False
        self.system_update_in_progress = False
        
        
        # Candle_hotspot
        self.candle_hotspot_file_path = os.path.join(self.boot_path, 'candle_hotspot.txt')
        self.candle_hotspot_password_file_path = os.path.join(self.boot_path, 'candle_hotspot_password.txt')
        self.candle_hotspot_ssid_file_path = os.path.join(self.boot_path, 'candle_hotspot_name.txt')
        self.candle_hotspot_5G_file_path = os.path.join(self.boot_path, 'candle_hotspot_5G.txt')
        self.candle_hotspot_net_number_file_path = os.path.join(self.boot_path, 'candle_hotspot_net_number.txt')
        self.candle_hotspot_block_ip4_internet_path = os.path.join(self.boot_path, 'candle_hotspot_block_ip4_internet.txt')
        self.candle_hotspot_block_ip6_internet_path = os.path.join(self.boot_path, 'candle_hotspot_block_ip6_internet.txt')
        self.candle_hotspot_home_network_access_path = os.path.join(self.boot_path, 'candle_hotspot_allow_access_to_main_network.txt')

        #self.performed_initial_wifi_scan = False
        self.hotspot_enabled = os.path.exists(self.candle_hotspot_file_path)
        self.hotspot_password = ""
        self.show_hotspot_password = False
        if os.path.exists(self.candle_hotspot_password_file_path):
            with open(self.candle_hotspot_password_file_path, "r") as file:
                self.hotspot_password = file.read()
                self.hotspot_password = self.hotspot_password.strip()
        
        self.hotspot_band_5G = False
        if os.path.isfile(self.candle_hotspot_5G_file_path):
            self.hotspot_band_5G = True
        
        #self.hotspot_mac_address = run_command("nmcli -t device show uap0 | grep HWADDR | cut -d':' -f2-7")
        #if self.hotspot_mac_address != None:
        #    self.hotspot_mac_address = self.hotspot_mac_address.strip()
        #    if "Error" in self.hotspot_mac_address:
        #        self.hotspot_mac_address = ""
        #    #elif ":" in self.hotspot_mac_address:
        #    #    self.hotspot_ssid = self.hotspot_ssid + " " + self.hotspot_mac_address[-5:].replace(":", "")
        
        self.hotspot_ssid_base = 'Candle'
        self.hotspot_ssid = 'Candle'
        self.do_not_ensure_hotspot_is_up_until = 0
        self.last_forced_hotspot_restart_timestamp = 0
        if os.path.isfile(os.path.join(self.boot_path,'/webthings_gateway_version.txt')):
            self.hotspot_ssid = 'Gateway'
        #actual_hotspot_ssid = run_command("nmcli con show Candle_hotspot | grep 802-11-wireless.ssid | cut -d : -f 2,3 | sed 's/,*$//g' | xargs")
        actual_hotspot_ssid = run_command("nmcli con show Candle_hotspot | grep 802-11-wireless.ssid | cut -d : -f 2,3 | sed 's/,*$//g' | xargs")
        actual_hotspot_ssid = str(actual_hotspot_ssid).rstrip()
        if actual_hotspot_ssid.startswith(self.hotspot_ssid_base):
            self.hotspot_ssid = actual_hotspot_ssid
        
        
        second_wifi_interface_check = str(run_command('ip link show'))
        if 'wlan1:' in second_wifi_interface_check:
            self.second_wifi_interface = 'wlan1'
        elif 'mlan1:' in second_wifi_interface_check:
            self.second_wifi_interface = 'mlan1'
        
        #print("actual_hotspot_ssid: -" + actual_hotspot_ssid + '-')
        self.sd_card_written_kbytes = '?'
        
        
        # Troubleshooting
        self.force_reboot_time = 0 # can be set to a time when the controllest must at the latest be restarted. Used by booting into safe mode as backup.
        
        
        try:
            if self.user_profile and os.path.isdir(str(self.user_profile['baseDir'])):
                self.user_partition_free_disk_space = int(run_command("df " + str(self.user_profile['baseDir']) + " | awk 'NR==2{print $4}' | tr -d '\n'"))
                total_memory = run_command("awk '/^MemTotal:/{print $2}' /proc/meminfo | tr -d '\n'")
                self.total_memory = int( int(''.join(filter(str.isdigit, total_memory))) / 1000)
                
                # How much space is there at the end of the SD card that isn't used?
                if not self.is_mac:
                    self.unused_volume_space = int(run_command("sudo parted /dev/mmcblk0 unit B print free | grep 'Free Space' | tail -n1 | awk '{print $3}' | tr -d 'B\n'"))
                #print("unused_volume_space: " + str(self.unused_volume_space))
            
                if self.unused_volume_space > 1000000000:
                    self.user_partition_expanded = False
            
                # Check total memory in system
                #total_memory = subprocess.check_output("awk '/^MemTotal:/{print $2}' /proc/meminfo", shell=True)
                #total_memory = total_memory.decode('utf-8')
                #
            
        except Exception as ex:
            print("caught error getting total memory or free user partition disk space: " + str(ex))
        
        self.ro_exists = False
        if os.path.isdir('/ro'):
            self.ro_exists = True
            
        self.files_check_exists = False
        if os.path.isfile(self.home_path + '/candle/files_check.sh'):
            self.files_check_exists = True
            
        self.exhibit_mode = False
        if os.path.isfile(self.boot_path + '/exhibit_mode.txt'):
            self.exhibit_mode = True
        
        # LOAD CONFIG
        try:
            self.add_from_config()
        except Exception as ex:
            print("Error loading config: " + str(ex))
            
        self.check_pipewire()
        
        if self.DEBUG:
            print("System bits: " + str(self.bits))
            print("unused volume space: " + str(self.unused_volume_space))
            print("self.pipewire_enabled: " + str(self.pipewire_enabled))
            print("self.pipewire_data: " + str(self.pipewire_data))
            print("self.detected_respeaker_type: " + str(self.detected_respeaker_type))
            


        if self.first_run:
            if len(self.pipewire_data['sinks'].keys()) > 1:
                if self.DEBUG:
                    print("at least one (real) audio output was found")
                for sink_id in self.pipewire_data['sinks']:
                    if self.DEBUG:
                        print("checking if pipewire sink_id is for 'virtual_combine_all_sinks': ", sink_id)
                    if self.pipewire_data['sinks'][sink_id]['node_name'] == 'virtual_combine_all_sinks':
                        if self.DEBUG:
                            print("first_run: setting this pipewire sink_id as the default: ", sink_id)
                        run_command('wpctl set-default ' + str(sink_id))



        # Remove hardware clock file if it exists and it should not be enabled
        if self.do_not_use_hardware_clock:
            if os.path.isfile(self.hardware_clock_file_path):
                if self.DEBUG:
                    print("removing " + str(self.hardware_clock_file_path))
                run_command('sudo rm ' + str(self.hardware_clock_file_path))
        else:
            self.hardware_clock_check()
        
        # Create local backups directory
        if not os.path.isdir(self.backup_dir):
            if self.DEBUG:
                print("creating backup directory in data path: " + str(self.backup_dir))
            os.mkdir(self.backup_dir)
        
        
        # Remove old actions script if it survived somehow
        if os.path.isfile(self.actions_file_path):
            if self.DEBUG:
                print("ERROR: old actions script still exists! Removing it now.")
            os.system('sudo rm ' + str(self.actions_file_path))
        
        
        # Remove rw-once file
        if os.path.isfile(self.boot_path + '/candle_rw_once.txt'):
            os.system('sudo rm ' + str(self.boot_path) + '/candle_rw_once.txt')
            if self.DEBUG:
                print("On next reboot the controller will be read-only again")
        else:
            if self.DEBUG:
                print("no candle_rw_once.txt file spotted")
        
        if os.path.isfile(self.boot_path + '/bootup_actions.sh'):
            print("bootup_actions.sh already exists. Maybe power-settings addon was restarted after preparing an update?")
            os.system('sudo rm ' + str(self.boot_path) + '/bootup_actions.sh')
        
        if os.path.isfile(self.boot_path + '/bootup_actions_failed.sh'):
            self.bootup_actions_failed = True 
            
            # clean up the bootup_actions file regardless because it will keep running even if the file is deleted
            os.system('sudo rm ' + str(self.boot_path) + '/bootup_actions_failed.sh')
            if self.DEBUG:
                print("bootup_actions_failed.sh detected")
                
        
        if os.path.isfile(self.boot_path + '/candle_stay_rw.txt'):
            if self.DEBUG:
                print("Note: Candle is in permanent RW mode.")
        
        
        # remove old download symlink if it somehow survived
        if os.path.islink(self.backup_download_dir):
            if self.DEBUG:
                print("unlinking download dir that survived somehow")
            os.system('unlink ' + self.backup_download_dir) # remove symlink, so the backup files can not longer be downloaded
        
        
        # Remove old restore file if it exists
        if os.path.isfile(self.restore_file_path):
            os.system('rm ' + str(self.restore_file_path))
            if self.DEBUG:
                print("removed old restore file")
        
        
        self.update_needs_two_reboots = False
        if not os.path.isfile(self.boot_path + '/candle_original_version.txt'):
            self.update_needs_two_reboots = True
        
        
        self.check_update_processes()
        
        
        if self.DEBUG:
            print("power settings: self.user_profile: " + str(self.user_profile))
            print("self.addon_dir: " + str(self.addon_dir))
            print("self.actions_file_path: " + str(self.actions_file_path))
            print("self.manager_proxy = " + str(self.manager_proxy))
            print("Created new API HANDLER: " + str(self.addon_id))
            print("user_profile: " + str(self.user_profile))
            print("actions_file_path: " + str(self.actions_file_path))
            #print("early_actions_file_path: " + str(self.early_actions_file_path))
            print("version_file_path: " + str(self.version_file_path))
            print("original_version_file_path: " + str(self.original_version_file_path))
            print("self.backup_file_path: " + str(self.backup_file_path))
            print("self.backup_download_dir: " + str(self.backup_download_dir))
            print("self.mosquitto_conf_file_path: " + str(self.mosquitto_conf_file_path))
                
        
        
        self.old_overlay_active = False
        self.post_bootup_actions_supported = False
        
        # Get Candle version
        self.candle_version = "unknown"
        self.candle_original_version="unknown"
        try:
            if os.path.isfile(self.version_file_path):
                with open(self.version_file_path) as f:
                    #self.candle_version = f.readlines()
                    self.candle_version = f.read()
                    self.candle_version = self.candle_version.strip()
                    if self.DEBUG:
                        print("\nself.candle_version: " + str(self.candle_version))
                        
            if os.path.isfile(self.original_version_file_path):
                with open(self.original_version_file_path) as f:
                    #self.candle_version = f.readlines()
                    self.candle_original_version = f.read()
                    self.candle_original_version = self.candle_original_version.strip()
                    if self.DEBUG:
                        print("\nself.candle_original_version: " + str(self.candle_original_version))


            if os.path.isfile(self.boot_path + '/cmdline.txt'):
                with open(self.boot_path + '/cmdline.txt') as f:
                    #self.candle_version = f.readlines()
                    cmdline = f.read()
                    if "boot=overlay" in cmdline:
                        if self.DEBUG:
                            print("detected old raspi-config overlay")
                        self.old_overlay_active = True
                    
            
            if os.path.isfile(str(self.late_sh_path)):
                with open(str(self.late_sh_path)) as f:
                    #self.candle_version = f.readlines()
                    late_sh_contents = f.read()
                    if "post_bootup_actions" in late_sh_contents:
                        if self.DEBUG:
                            print("post_bootup_actions are supported")
                        self.post_bootup_actions_supported = True
            

        except Exception as ex:
            if self.DEBUG:
                print("Error getting Candle versions: " + str(ex))
        
        # Connected via ethernet?
        self.ethernet_connected = False
        self.check_ethernet_connected()
        
        # get backup context, such as disk size
        self.update_backup_info()
        
        # get recovery partition version
        #if str(self.candle_version).startswith('2') or os.path.isfile('/boot/firmware/developer.txt'):
        #self.check_recovery_partition()
        
        
        # Check if anonymous MQTT access is currently allowed
        try:
            with open(self.mosquitto_conf_file_path) as file:

               df = file.read()
               if self.DEBUG:
                   print("mosquitto_conf: " + str(df))
               
               if 'allow_anonymous true' in df:
                   self.allow_anonymous_mqtt = True
                   
        except Exception as ex:
            if self.DEBUG:
                print("Error reading MQTT config file: " + str(ex))
           
        if self.DEBUG:
            print("self.allow_anonymous_mqtt: " + str(self.allow_anonymous_mqtt))
        
        #if self.first_run:
        #    restart_network_timestamp_before = time.time()
        #    os.system('echo "Candle: power settings: first run: restarting NetworkManager" | sudo tee -a /dev/kmsg')
        #    os.system('sudo systemctl restart NetworkManager.service')
        #    time.sleep(3)
        #    os.system('sudo systemctl restart candle_hotspot.service')
        #    os.system('echo "Candle: power settings: first run: restarting NetworkManager took: ' + str(time.time() - restart_network_timestamp_before) + ' seconds" | sudo tee -a /dev/kmsg')
        #    time.sleep(3)

        self.detect_printers()

        self.manager_proxy.add_api_handler(self)
        
        self.clock_thread = threading.Thread(target=self.clock)
        self.clock_thread.daemon = True
        self.clock_thread.start()
        
        if self.persistent_changed:
            self.save_persistent_data()
        
        
        



        
    # Read the settings from the add-on settings page
    def add_from_config(self):
        """Attempt to add all configured devices."""
        try:
            database = Database(self.addon_id)
            if not database.open():
                print("Could not open settings database")
                #self.close_proxy()
                return
            
            config = database.load_config()
            database.close()
            
        except Exception as ex:
            print("Error! Failed to open settings database: " + str(ex))
            #self.close_proxy()
        
        if not config:
            print("Error loading config from database. Using defaults.")
            return
            
        if 'Debug' in config:
            self.DEBUG = bool(config['Debug'])
            if self.DEBUG:
                print("-Debug preference was in config: " + str(self.DEBUG))

        if 'Do not use hardware clock' in config:
            self.do_not_use_hardware_clock = bool(config['Do not use hardware clock'])
            if self.DEBUG:
                print("-Do not use hardware clock preference was in config: " + str(self.do_not_use_hardware_clock))

        if 'Display standby delay' in config:
            self.display_standby_delay = int(config['Display standby delay']) * 60
            if self.DEBUG:
                print("-Display standby delay preference was in config: " + str(self.display_standby_delay))
                
        #if 'Show hotspot password' in config:
        #    self.show_hotspot_password = bool(config['Show hotspot password'])
        #    if self.DEBUG:
        #        print("-Show hotspot password preference was in config: " + str(self.show_hotspot_password))
                
                
    
    
    def clock(self):
        if self.DEBUG:
            print("in clock")
        

        slow_loop_counter = 0
        while self.running:
            time.sleep(.5)
            if self.should_start_recovery_update == True:
                if self.DEBUG:
                    print("should_start_recovery_update was True. Calling update_recovery_partition")
                self.should_start_recovery_update = False
                self.update_recovery_partition()
            
            new_lsusb = str(run_command('lsusb'))
            if new_lsusb != self.previous_lsusb:
                
                if self.previous_lsusb != '':
                    if self.DEBUG:
                        if len(new_lsusb.splitlines()) > len(self.previous_lsusb.splitlines()):
                            print("MORE USB devices detected: \n")
                        else:
                            print("LESS USB devices detected: \n")
                        print(str(new_lsusb) + '\n')
                    self.apply_display_rotation() # The display's USB touch controller may lose it's orientation, so it must be restored
                    
                self.previous_lsusb = new_lsusb
    
            if self.force_reboot_time > 0 and self.force_reboot_time < time.time():
                self.force_reboot_time = 0
                if self.DEBUG:
                    print("FORCING REBOOT based on self.force_reboot_time")
                os.system('sudo reboot now')
                break
            
            #self.start_timestamp = time.time()
            #self.created_addon_backups = False
            #self.addon_backups_dir
            if self.created_addon_backups == False and time.time() - self.start_timestamp > 3600:
                if self.DEBUG:
                    print("clock: time to create an initial backup of any (new) addons")
                self.created_addon_backups = True
                self.initial_addons_backup()
    
            
            if self.last_kiosk_ping_time > 0 and self.last_kiosk_ping_time < time.time() - 30:
                self.last_kiosk_ping_time = 0
                if self.DEBUG:
                    print("clock: last kiosk ping was more than 30 seconds ago")
                chrome_check = str(run_command('ps aux | grep chrom'))
                if 'chromium' in chrome_check:
                    if self.DEBUG:
                        print("clock: refreshing browser window")
                    os.system('DISPLAY=:0 xdotool key ctrl+r')


            slow_loop_counter += 1
            if slow_loop_counter > 60: # 30 seconds
                slow_loop_counter = 0
                
                now_stamp = int(time.time())

                if now_stamp > self.start_timestamp + 85:
                    if os.path.isfile(self.candle_hotspot_file_path):
                        ip_check = str(run_command('ip link show'))
                        for line in ip_check.splitlines():

                            if 'wlan1:' in ip_check:
                                if 'wlan1:' in line and ' state DOWN ' in line:
                                    if self.last_forced_hotspot_restart_timestamp < now_stamp - 300:
                                        if self.DEBUG:
                                            print("slow loop: wlan1 was DOWN, forcing wlan1 UP by restarting candle_hotspot.service")
                                        run_command('sudo systemctl restart candle_hotspot.service')
                                        self.last_forced_hotspot_restart_timestamp = now_stamp
                                    else:
                                        if self.DEBUG:
                                            print("slow loop: wlan1 is DOWN, but candle_hotspot.service was already restarted in the last 5 minutes. Not intervening.")
                                elif 'wlan1:' in line and ' mode DORMANT ' in line and self.last_forced_hotspot_restart_timestamp < now_stamp - 20:
                                    if self.DEBUG:
                                        print("slow loop: wlan1 is DORMANT. Doing 'ip link set wlan1 up'")
                                    run_command('sudo ip link set wlan1 mode default')

                            elif 'uap0:' in ip_check:
                                if 'uap0:' in line and ' state DOWN ' in line:
                                    if self.last_forced_hotspot_restart_timestamp < now_stamp - 300:
                                        if self.DEBUG:
                                            print("slow loop: uap0 was DOWN, forcing uap0 UP by restarting candle_hotspot.service")
                                        run_command('sudo systemctl restart candle_hotspot.service')
                                        self.last_forced_hotspot_restart_timestamp = now_stamp
                                    else:
                                        if self.DEBUG:
                                            print("slow loop: uap0 is DOWN, but candle_hotspot.service was already restarted in the last 5 minutes. Not intervening.")
                                elif 'uap0:' in line and ' mode DORMANT ' in line and self.last_forced_hotspot_restart_timestamp < now_stamp - 20:
                                    if self.DEBUG:
                                        print("slow loop: uap0 is DORMANT. Doing 'ip link set uap0 mode default'")
                                    run_command('sudo ip link set uap0 mode default')
                else:
                    if self.DEBUG:
                        print("power settings: at slow loop interval, but the addon was started relatively recently, so not meddling with network interfaces yet")
    



    
    def get_hotspot_arp(self,intensive_scan=False):
        result = []
        
        hotspot_base_ip = '192.168.12'
        if os.path.isfile(self.candle_hotspot_net_number_file_path):
            net_number = str(run_command('cat ' + str(self.candle_hotspot_net_number_file_path)))
            if net_number.isdigit():
                hotspot_base_ip = '172.16.' + str(net_number)
        if self.DEBUG:
            print("debug: get_hotspot_arp: hotspot IP address base: ", hotspot_base_ip)
        
        hotspot_arp_list = run_command("cat /proc/net/arp | tail -n +2 | grep '" + str(hotspot_base_ip) + ".'")
        if isinstance(hotspot_arp_list,str):
            for line in str(hotspot_arp_list).splitlines():
                if hotspot_base_ip in str(line):
                    if hotspot_base_ip + ".1 " in str(line):
                        pass
                    else:
                        
                        ip = str(line).split(' ')[0]
                        if valid_ip(ip):
                            name = ip
                            # nmblookup is only installed if Samba is installed. And even then, it's not a great source.
                            #if intensive_scan:
                            #    lookup_result = str(run_command("timeout 1 nmblookup -A " + str(ip) + " | grep '<00>' | awk '{print $1}'"))
                            #    if len(lookup_result) > 3 and lookup_result != 'None' and 'No reply from' not in lookup_result:
                            #        name = lookup_result
                        
                            result.append({'ip':ip ,'name':name})
        return result
        
        
    
    
    def detect_touchscreen(self):
        touch_test = run_command("udevadm info -q all -n /dev/input/event* | grep 'ID_INPUT_TOUCHSCREEN=1'")
        if touch_test == None:
            self.touchscreen_detected = False
            return False
        elif 'E: ID_INPUT_TOUCHSCREEN=1' in touch_test:
            self.touchscreen_detected = True
            return True
        else:
            self.touchscreen_detected = False
            return False
        
    
        
    def set_display_resolutions(self):
        if self.DEBUG:
            print("in set_display_resolutions")
        
        if self.display_port1_name:
            [ self.display1_width, self.display1_height ] = self.get_hdmi_port_resolution(self.display_port1_name)
            if self.DEBUG:
                print("self.display1_width: " + str(self.display1_width))

            if 'display_resolution_' + str(self.display_port1_name) in self.persistent_data:
                reso1 = str(self.persistent_data['display_resolution_' + str(self.display_port1_name)])
                if str(self.display1_width) + 'x' + str(self.display1_height) != reso1:
                    if self.DEBUG:
                        print("setting display port1: "  + str(self.display_port1_name) + ", to: " + reso1)
                    if reso1 == 'default':
                        os.system('DISPLAY=:0 xrandr --output ' + str(self.display_port1_name) + ' --auto')
                    else:
                        os.system('DISPLAY=:0 xrandr --output ' + str(self.display_port1_name) + ' --mode ' + str(reso1) + ' --rate 60')
                
        
        if self.display_port2_name:
            [ self.display2_width, self.display2_height ] = self.get_hdmi_port_resolution(self.display_port2_name)
            if self.DEBUG:
                print("self.display2_width: " + str(self.display2_width))

            if 'display_resolution_' + str(self.display_port2_name) in self.persistent_data:
                reso2 = str(self.persistent_data['display_resolution_' + str(self.display_port2_name)])
                if str(self.display2_width) + 'x' + str(self.display2_height) != reso2:
                    if self.DEBUG:
                        print("setting display port2: "  + str(self.display_port2_name) + ", to: " + reso2)
                    if reso2 == 'default':
                        os.system('DISPLAY=:0 xrandr --output ' + str(self.display_port2_name) + ' --auto')
                    else:
                        os.system('DISPLAY=:0 xrandr --output ' + str(self.display_port2_name) + ' --mode ' + str(reso2) + ' --rate 60')
            
            
            
    def find_display_rotation(self):
        try:
            # Get rotation
            if self.display_port1_name:
                display1_rotation_output = run_command("DISPLAY=:0 xrandr --query --verbose | grep '" + str(self.display_port1_name) + "' | cut -d ' ' -f 6")
                if display1_rotation_output:
                    self.display1_rotation = 0
                    if 'left' in display1_rotation_output:
                        self.display1_rotation = 90 # NOT SURE IF THIS IS RIGHT
                    elif 'right' in display1_rotation_output:
                        self.display1_rotation = 270 # NOT SURE IF THIS IS RIGHT
                    if 'inverted' in display1_rotation_output:
                        self.display1_rotation = 180
                    
            if self.display_port2_name:
                display2_rotation_output = run_command("DISPLAY=:0 xrandr --query --verbose | grep '" + str(self.display_port2_name) + "' | cut -d ' ' -f 6")
                if display2_rotation_output:
                    self.display2_rotation = 0
                    if 'left' in display2_rotation_output:
                        self.display2_rotation = 90 # NOT SURE IF THIS IS RIGHT
                    elif 'right' in display2_rotation_output:
                        self.display2_rotation = 270 # NOT SURE IF THIS IS RIGHT
                    if 'inverted' in display2_rotation_output:
                        self.display2_rotation = 180

            
            if os.path.exists(self.rotate_display_path):
                if self.display1_rotation == 0:
                    if self.DEBUG:
                        print("WARNING, display 1 rotation mismatch, forcing to 180 from: ", self.display1_rotation)
                    self.display1_rotation = 180
                if self.display2_rotation == 0:
                    if self.DEBUG:
                        print("WARNING, display 2 rotation mismatch, forcing to 180 from: ", self.display2_rotation)
                    self.display2_rotation = 180
            else:
                if self.display1_rotation == 180:
                    if self.DEBUG:
                        print("WARNING, display 1 rotation mismatch, forcing to 0 from: ", self.display1_rotation)
                    self.display1_rotation = 0
                if self.display2_rotation == 180:
                    if self.DEBUG:
                        print("WARNING, display 2 rotation mismatch, forcing to 0 from: ", self.display2_rotation)
                    self.display2_rotation = 0
                                

        except Exception as ex:
            if self.DEBUG:
                print("caught error in find_display_rotation: ", ex)
       
            
    
    
    def set_display_rotation(self,display=None,rotation=0):
        if self.DEBUG:
            print("in set_display_rotation. Desired rotation: ", rotation)
        
        if os.path.isdir('/sys'):
            # Display rotation
            if int(rotation) == 0:
                if os.path.isfile(self.rotate_display_path):
                    os.system('sudo rm ' + str(self.rotate_display_path))
                if self.display1_width != 0:
                    os.system('DISPLAY=:0 xrandr --output ' + str(self.display_port1_name) + ' --rotate normal')
            
                if self.display2_width != 0:
                    os.system('DISPLAY=:0 xrandr --output ' + str(self.display_port2_name) + ' --rotate normal')
            
            elif int(rotation) == 180:
                os.system('sudo touch ' + str(self.rotate_display_path))
                if self.display1_width != 0:
                    os.system('DISPLAY=:0 xrandr --output ' + str(self.display_port1_name) + ' --rotate inverted')
                if self.display2_width != 0:
                    os.system('DISPLAY=:0 xrandr --output ' + str(self.display_port2_name) + ' --rotate inverted')
            
            
            # Touch input rotation
            pointer_output = run_command("DISPLAY=:0 xinput | grep pointer | tail -n +2 | grep -v ' XTEST '") #  | cut -f1 -d$'\t'     # | grep -v ' XTEST '
            if pointer_output != None:
                for line in str(pointer_output).splitlines():
                    if self.DEBUG:
                        print("pointer_output line: " + str(line))
                
                    input_name = re.split(r'\t+', line)[0]
                    #print("input_name again: " + str(input_name))
                
                    input_name = input_name[5:].strip()
                
                    if self.DEBUG:
                        print("input_name again2: " + str(input_name))
                        print("intended int(rotation): " + str(int(rotation)))
                
                    if int(rotation) == 0:
                        os.system("DISPLAY=:0 xinput --set-prop '" + str(input_name) + "' 'Coordinate Transformation Matrix' 1 0 0 0 1 0 0 0 1")
                    else:
                        os.system("DISPLAY=:0 xinput --set-prop '" + str(input_name) + "' 'Coordinate Transformation Matrix' -1 0 1 0 -1 1 0 0 1")
            
             
            
    def get_hdmi_port_resolution(self, hdmi_port_name=''):
        if self.DEBUG:
            print("in get_hdmi_port_resolution. hdmi_port_name: " + str(hdmi_port_name))
        try:
            if os.path.isdir('/sys'):
                if len(str(hdmi_port_name)) > 2:
                    connected_check = run_command('DISPLAY=:0 xrandr | grep " connected" | grep ' + str(hdmi_port_name))
                    if self.DEBUG:
                        print("power-settings debug: connected_check: " + str(connected_check))
                    if connected_check != None and len(str(connected_check)) > 5 and '+' in str(connected_check):
                        #connected_check = connected_check[connected_check.find(' connected'):]
                        connected_check = connected_check[:connected_check.find('+')]
                        connected_check = connected_check.split(' ')[-1]
                        connected_check = connected_check.strip()
                        if self.DEBUG:
                            print("power-settings debug: stripped connected_check: " + str(connected_check))
                        if 'x' in connected_check:
                            connected_check_parts = connected_check.split('x')
                            if connected_check_parts[0] == str(int(connected_check_parts[0])) and connected_check_parts[1] == str(int(connected_check_parts[1])):
                                if self.DEBUG:
                                    print("power-settings debug: resolution: " + str(connected_check_parts))
                                return connected_check_parts
        except Exception as ex:
            print("Error in in get_hdmi_port_resolution: " + str(ex))
        
        if self.DEBUG:
            print("get_hdmi_port_resolution: failed to extract resolution. hdmi_port_name: " + str(hdmi_port_name))
        return [0,0]
        
        
        
    def check_update_processes(self):
        if os.path.isdir(self.boot_path):
            check_bootup_actions_running = run_command("sudo ps aux | grep bootup_action")
            if self.DEBUG:
                print("checking for bootup_actions in ps aux output: " + str(check_bootup_actions_running))
            if os.path.exists(self.boot_path + '/bootup_actions_failed.sh'):
                if self.boot_path + "/bootup_actions" in check_bootup_actions_running:
                    if self.DEBUG:
                        print("BOOTUP ACTIONS SEEMS TO BE RUNNING!")
                    self.system_update_in_progress = True
                elif self.boot_path + "/post_bootup_actions" in check_bootup_actions_running:
                    if self.DEBUG:
                        print("POST BOOTUP ACTIONS SEEMS TO BE RUNNING!")
                    self.system_update_in_progress = True
                else:
                    self.system_update_in_progress = False
            else:
                self.system_update_in_progress = False
        
            if self.DEBUG:
                if self.system_update_in_progress == False:
                    print("no system update in progress")
        
        
        
    # Check if an i2c hardware clock module is installed
    def hardware_clock_check(self):
        try:
            if os.path.isdir('/sys'):
                init_hardware_clock = False
                i2c_check = run_command("sudo i2cdetect -y 1")
                if i2c_check != None:
                    for line in str(i2c_check).splitlines():
                        if self.DEBUG:
                            print(line)
                        if line.startswith( '60:' ):
                            if '-- 68 --' in line or '-- UU --' in line:
                                self.hardware_clock_detected = True
                                if self.DEBUG:
                                    print("Hardware clock detected")
                                
                            if '-- 68 --' in line:
                                init_hardware_clock = True
            
                if init_hardware_clock:
                    if self.DEBUG:
                        print("Initializing hardware clock")
                
                        os.system('sudo modprobe rtc-ds1307')
                        os.system('echo "ds1307 0x68" | sudo tee /sys/class/i2c-adapter/i2c-1/new_device')

                    if os.path.isfile(self.hardware_clock_file_path):
                        # The hardware clock has already been set
                    
                        # Check if the hardware clock date is newer?
                        hardware_clock_time = run_command("sudo hwclock -r")
                        if self.DEBUG:
                            print("hardware_clock_time: " + str(hardware_clock_time))
                        
                        hardware_clock_time = hardware_clock_time.rstrip()
                        #hardware_clock_date = datetime.strptime(hardware_clock_time, '%Y-%m-%d')
                        #hardware_clock_date = datetime.datetime.fromisoformat(hardware_clock_time)
                    
                        # "2021-08-08"
                        # 2022-05-24 00:06:26.623920+02:00
                    
                        hardware_clock_date = datetime.datetime.strptime(hardware_clock_time, "%Y-%m-%d %H:%M:%S.%f%z") 
                        if hardware_clock_date.timestamp() > (datetime.datetime.now().timestamp() - 86400):
                            if self.DEBUG:
                                print("SETTING LOCAL CLOCK FROM HARDWARE CLOCK")
                            # Set the system clock based on the hardware clock
                            os.system('sudo hwclock -s')
                    
                    else:
                        # The hardware clock should be set
                        if self.DEBUG:
                            print("Setting initial hardware clock, creating " + str(self.hardware_clock_file_path))
                        os.system('sudo hwclock -w')
                        os.system('sudo touch ' + self.hardware_clock_file_path)
                
                else:
                    if self.DEBUG:
                        print("No need to init hardware clock module (does not exist, or has already been initialised). hardware_clock_detected: " + str(self.hardware_clock_detected))
                    if os.path.isfile(self.hardware_clock_file_path):
                        os.system('sudo rm ' + str(self.hardware_clock_file_path))
            
        except Exception as ex:
            if self.DEBUG:
                print("Error in hardware_clock_check: " + str(ex))
        
        
        
    def check_ethernet_connected(self):
        try:
            if os.path.isdir('/sys'):
                ethernet_state = run_command('cat /sys/class/net/eth0/operstate')
                if self.DEBUG:
                    print("ethernet_state: " + str(ethernet_state))
                cable_needed = False
                if 'down' in ethernet_state:
                    if self.DEBUG:
                        print("No ethernet cable connected")
                    cable_needed = True
                else:
                    if self.DEBUG:
                        print("Ethernet cable seems connected")
                self.ethernet_connected = not cable_needed
        except Exception as ex:
            if self.DEBUG:
                print("caught error in check_ethernet_connection: " + str(ex))

    
    def apply_display_rotation(self):
        if self.DEBUG:
            print("in apply_display_rotation.  self.display1_width, self.display2_width:", self.display1_width, self.display2_width)
        
        if self.display1_width != 0:
            self.set_display_rotation(None,self.display1_rotation)
            
        if self.display2_width != 0:
            self.set_display_rotation(None,self.display2_rotation)



    def handle_request(self, request):
        """
        Handle a new API request for this handler.

        request -- APIRequest object
        """
        
        try:
        
            if request.method != 'POST':
                return APIResponse(status=404)
            
            if request.path == '/init' or request.path == '/set-time' or request.path == '/set-ntp' or request.path == '/shutdown' or request.path == '/reboot' or request.path == '/restart' or request.path == '/close_browser' or request.path == '/restart_kiosk' or request.path == '/ajax' or request.path == '/save' or request.path == '/kiosk_ping':

                if self.DEBUG:
                    print("debug: -API request at: " + str(request.path))

                try:
                    
                    if request.path == '/kiosk_ping':
                        self.last_kiosk_ping_time = int(time.time())
                    
                    
                    elif request.path == '/init':
                        response = {}
                        
                        shell_date = ""
                        if self.DEBUG:
                            print("\ndebug: in /init")
                        try:
                            now = datetime.datetime.now()
                            current_ntp_state = True
                        
                            try:
                                local_update_via_recovery_aborted = self.update_via_recovery_aborted
                                self.update_via_recovery_aborted = False
                            
                                local_update_via_recovery_interupted = self.update_via_recovery_interupted
                                self.update_via_recovery_interupted = False
                                
                                self.ssh_state = os.path.isfile(self.boot_path + '/candle_ssh.txt')
                                
                                dmesg_output = run_command("dmesg --level=err,warn")
                                if isinstance(dmesg_output,str):
                                    self.disk_errors = 0
                                    for line in str(dmesg_output).splitlines():
                                        if 'I/O error, dev mmcblk0' in line:
                                            self.disk_errors += 2
                                        elif 'mmc0: timeout waiting for hardware interrupt' in line:
                                             self.disk_errors += 1
                                        
                                the_hotspot_password = ''
                                #if self.persistent_data['show_hotspot_password'] == True:
                                if self.show_hotspot_password and self.show_hotspot_password == True:
                                    the_hotspot_password = self.hotspot_password
                                
                                if os.path.isdir(self.boot_path):
                                    self.check_update_processes()
                                    self.update_backup_info()

                                    timedate_check = run_command("timedatectl show")
                                    if timedate_check != None:
                                        for line in str(timedate_check).splitlines():
                                            if self.DEBUG:
                                                print("timedate_check line: " + str(line))
                                            if line.startswith( 'NTP=no' ):
                                                current_ntp_state = False
                                        
                                    shell_date = run_command("date")
                                    if self.DEBUG:
                                        print("shell_date: " + str(shell_date))
                                    #just_updated_via_recovery = self.just_updated_via_recovery
                                    #self.just_updated_via_recovery = False
                                    
                                    self.usb_gadget_mode_info = run_command('sudo rpi-usb-gadget status').replace('\x1b[33m','').replace('\x1b[0m','').rstrip()
                                    
                                    hotspot_arp_list = self.get_hotspot_arp()
                                    hotspot_arp_list = str(hotspot_arp_list)
                                    if self.DEBUG:
                                        print("hotspot_arp_list: " + str(hotspot_arp_list))
                                
                                response = {'hours':now.hour,
                                            'minutes':now.minute,
                                            'shell_date':shell_date,
                                            'ntp':current_ntp_state,
                                            'backup_exists':self.backup_file_exists,
                                            'restore_exists':self.restore_file_exists,
                                            'disk_usage':self.disk_usage,
                                            'allow_anonymous_mqtt':self.allow_anonymous_mqtt, 
                                            'hardware_clock_detected':self.hardware_clock_detected,
                                            'exhibit_mode':self.exhibit_mode,
                                            'candle_version':self.candle_version,
                                            'candle_original_version':self.candle_original_version,
                                            'bootup_actions_failed':self.bootup_actions_failed,
                                            'system_update_in_progress':self.system_update_in_progress,
                                            'files_check_exists':self.files_check_exists,
                                            'live_update_attempted':self.live_update_attempted,
                                            'ro_exists':self.ro_exists,
                                            'old_overlay_active':self.old_overlay_active,
                                            'post_bootup_actions_supported':self.post_bootup_actions_supported,
                                            'update_needs_two_reboots':self.update_needs_two_reboots,
                                            'bits':self.bits,
                                            'recovery_version':self.recovery_version,
                                            'alt_candle_version':self.alt_candle_version,
                                            'latest_recovery_version':self.latest_recovery_version,
                                            'busy_updating_recovery':self.busy_updating_recovery,
                                            'recovery_partition_exists':self.recovery_partition_exists,
                                            'allow_update_via_recovery':self.allow_update_via_recovery,
                                            'updating_recovery_failed':self.updating_recovery_failed,
                                            'update_via_recovery_aborted':local_update_via_recovery_aborted,
                                            'update_via_recovery_interupted':local_update_via_recovery_interupted,
                                            'user_partition_expanded':self.user_partition_expanded,
                                            'unused_volume_space': self.unused_volume_space,
                                            'device_model':str(self.device_model).rstrip(),
                                            'device_kernel':str(self.device_kernel).rstrip(),
                                            'device_linux':str(self.device_linux).rstrip(),
                                            'device_sd_card_size':self.device_sd_card_size,
                                            'has_cups':self.has_cups,
                                            'pipewire_enabled':self.pipewire_enabled,
                                            'user_partition_expansion_failed': self.user_partition_expansion_failed,
                                            'hotspot_enabled':self.hotspot_enabled,
                                            'hotspot_ssid':self.hotspot_ssid,
                                            'hotspot_password':the_hotspot_password,
                                            'hotspot_password_length':len(self.hotspot_password),
                                            'hotspot_connected_devices':hotspot_arp_list,
                                            'second_wifi_interface':self.second_wifi_interface,
                                            'disk_errors':self.disk_errors,
                                            'usb_gadget_mode_enabled':self.usb_gadget_mode_enabled, # deprecated, not really all that useful for a normal Raspberry Pi
                                            'usb_gadget_mode_auto_connect':self.persistent_data['usb_gadget_mode_auto_connect'],
                                            'usb_gadget_mode_info':self.usb_gadget_mode_info,
                                            'safe_mode_is_active':self.safe_mode_is_active,
                                            'ran_out_of_memory':self.ran_out_of_memory,
                                            'ssh_state':self.ssh_state,
                                            'debug':self.DEBUG
                                        }
                                        
                            except Exception as ex:
                                if self.DEBUG:
                                    print("caught error in /init response preparation: " + str(ex))
                            
                            if self.DEBUG:
                                print("debug: init response: " + str(response))
                                
                        except Exception as ex:
                            print("caught general error handling call to /init: " + str(ex))
                        
                        return APIResponse(
                          status=200,
                          content_type='application/json',
                          content=json.dumps(response),
                        )
                    
                    
                    
                    
                    elif request.path == '/ajax':
                        if 'action' in request.body:
                            action = request.body['action']
                        
                            
                            # FACTORY RESET
                            if action == 'reset':
                                state = False
                                if self.exhibit_mode == False:
                                    keep_z2m = False
                                    if 'keep_z2m' in request.body:
                                        keep_z2m = bool(request.body['keep_z2m'])
                                
                                    keep_bluetooth = False
                                    if 'keep_bluetooth' in request.body:
                                        keep_bluetooth = bool(request.body['keep_bluetooth'])

                                    keep_matter = False
                                    if 'keep_matter' in request.body:
                                        keep_matter = bool(request.body['keep_matter'])
                                
                                    deep_erase = False
                                    if 'deep_erase' in request.body:
                                        deep_erase = bool(request.body['deep_erase'])
                                        

                                    if self.DEBUG:
                                        print("creating/removing keep files")
                                
                                    # Set the preference files about keeping Z2M and Bluetooth in the boot folder
                                    if keep_z2m:
                                        if self.DEBUG:
                                            print("creating keep_z2m.txt")
                                        os.system('sudo touch ' + self.keep_z2m_file_path)
                                    else:
                                        if self.DEBUG:
                                            print("removing keep_z2m.txt")
                                        os.system('sudo rm -f ' + self.keep_z2m_file_path)
                                    
                                    if keep_bluetooth:
                                        if self.DEBUG:
                                            print("creating keep_bluetooth.txt")
                                        os.system('sudo touch ' + self.keep_bluetooth_file_path)
                                    else:
                                        if self.DEBUG:
                                            print("removing keep_bluetooth.txt")
                                        os.system('sudo rm -f ' + self.keep_bluetooth_file_path)

                                    if keep_matter:
                                        if self.DEBUG:
                                            print("creating keep_matter.txt")
                                        os.system('sudo touch ' + self.keep_matter_file_path)
                                    else:
                                        if self.DEBUG:
                                            print("removing keep_matter.txt")
                                        os.system('sudo rm -f ' + self.keep_matter_file_path)

                                    if deep_erase:
                                        if self.DEBUG:
                                            print("creating candle_zero_fill.txt (for deep_erase)")
                                        os.system('sudo touch ' + self.candle_zero_fill_file_path)
                                    else:
                                        if self.DEBUG:
                                            print("removing candle_zero_fill.txt")
                                        os.system('sudo rm -f ' + self.candle_zero_fill_file_path)
                                       
                                    
                                
                                    # Place the factory reset file in the correct location so that it will be activated at boot.
                                    os.system('sudo cp ' + str(self.factory_reset_script_path) + ' ' + str(self.actions_file_path))
                                    state = True
                                    #textfile = open(self.actions_file_path, "w")
                                    #a = textfile.write(reset_z2m)
                                    #textfile.close()
                                
                                    #os.spawnve(os.P_NOWAIT, "/bin/bash", ["-c", "/home/pi/longrun.sh"])
                                    #os.spawnve(os.P_NOWAIT, "/bin/bash", ["-c", "/home/pi/longrun.sh"], os.environ)
                                    #os.spawnlpe(os.P_DETACH,"/bin/bash", "/bin/bash", '/home/pi/longrun.sh','&')        
                                    #subprocess.Popen(["nohup", "/bin/bash", "~/.webthings/addons/power-settings/factory_reset.sh"])
                                
                                    #DETACHED_PROCESS = 0x00000008
                                    #CREATE_NEW_PROCESS_GROUP = 0x00000200
                                    #pid = Popen([script, param], shell=True, stdin=PIPE, stdout=PIPE, stderr=PIPE,
                                    #            creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP)
                                    #subprocess.Popen(["nohup", "/bin/bash", "/home/pi/longrun.sh", reset_z2m], shell=True, stdin=PIPE, stdout=PIPE, stderr=PIPE,
                                    #            creationflags=DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP)
                                    #os.system('sudo chmod +x ~/.webthings/addons/power-settings/factory_reset.sh') 
                                    #os.system('/home/pi/.webthings/addons/power-settings/factory_reset.sh ' + str(reset_z2m) + " &")
                                
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state}),
                                )
                                
                                
                                
                            # GET AUDIO INFO
                            
                            elif action == 'audio_init':
                                state = True
                                self.check_pipewire()
                                
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state,
                                          'pipewire_enabled':self.pipewire_enabled,
                                          'pipewire_data':self.pipewire_data,
                                          'detected_respeaker_type':self.detected_respeaker_type,
                                          'selected_respeaker_type':self.persistent_data['selected_respeaker_type'],
                                          }),
                                )
                            
                                
                            elif action == 'set_audio':
                                state = False
                                response = ''
                                if self.exhibit_mode == False and self.pipewire_enabled:
                                    
                                    if 'default_id' in request.body:
                                        if self.DEBUG:
                                            print("set_audio: setting default pipewire output to default_id: ", str(request.body['default_id']))
                                        response = run_command('wpctl set-default ' + shlex.quote(str(int(request.body['default_id']))))
                                        self.check_pipewire()
                                        state = True
                                        
                                    elif 'pipewire_id' in request.body and 'volume' in request.body:
                                        if self.DEBUG:
                                            print("set_audio: setting volume of pipewire_id: ", str(request.body['pipewire_id']), ", to: ", str(request.body['volume']))
                                        response = run_command('wpctl set-volume ' + shlex.quote(str(int(request.body['pipewire_id']))) + ' ' + shlex.quote(str(int(float(request.body['volume']))) + '%'))
                                        #self.check_pipewire()
                                        state = True
                                        if self.DEBUG:
                                            print("set_audio: wpctl set-volume output: ", response)
                
                                        
                                    
                                    #if 'sink_volume' in request.body and :
                                    #    pass
                                    #if 'source_volume' in request.body:
                                    #    pass
                                        
                                
                                
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({
                                          'state':state,
                                          'pipewire_enabled':self.pipewire_enabled,
                                          'pipewire_data':self.pipewire_data,
                                          'response':response
                                          }),
                                )
                                
                                
                            
                            elif action == 'set_respeaker_type':
                                state = False
                                try:
                                    respeaker_options_keys = ['','2mic-v1_0','2mic-v2_0','4mic','6mic']
                                    if self.exhibit_mode == False and 'selected_respeaker_type' in request.body and isinstance(request.body['selected_respeaker_type'],str):
                                        selected_respeaker_type = str(request.body['selected_respeaker_type'])
                                        if self.DEBUG:
                                            print("selected_respeaker_type: ", selected_respeaker_type)
                                        if selected_respeaker_type in respeaker_options_keys:
                                            self.persistent_data['selected_respeaker_type'] = request.body['selected_respeaker_type']
                                            if 'respeaker' in self.persistent_data['config_txt_lines']:
                                                del self.persistent_data['config_txt_lines']['respeaker']
                                            if selected_respeaker_type != '':
                                                self.persistent_data['config_txt_lines']['respeaker'] = ['dtoverlay=respeaker-' + str(self.persistent_data['selected_respeaker_type'])]
                                                os.system('sudo touch ' + str(self.boot_path) + '/candle_respeaker.txt')
                                            elif os.path.isfile(str(self.boot_path) + '/candle_respeaker.txt'):
                                                os.system('sudo rm ' + str(self.boot_path) + '/candle_respeaker.txt')  
                                            if self.DEBUG:
                                                print("self.persistent_data['config_txt_lines']: ", json.dumps(self.persistent_data['config_txt_lines'],indent=4))
                                                print("calling update_config_txt")
                                            if self.update_config_txt() == True:
                                                self.save_persistent_data()
                                                state = True
                                        else:
                                            if self.DEBUG:
                                                print("Error, invalid respeaker type provided: ", selected_respeaker_type)
                                except Exception as ex:
                                    if self.DEBUG:
                                        print("caught error in set_respeaker_type: ", ex)
                                
                                    
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({
                                          'state':state,
                                          }),
                                )
                                
                            
                            
                            
                            
                            
                                
                            # GET DISPLAY INFO
                                
                            elif action == 'display_init':
                                state = False
                                
                                self.display1_available = False
                                self.display2_available = False
                                self.display1_power = False
                                self.display2_power = False
                                self.display1_details = ''
                                self.display2_details = ''
                                self.display1_name = 'Display 1'
                                self.display2_name = 'Display 2'
                                self.display1_width = 0
                                self.display1_height = 0
                                self.display2_width = 0
                                self.display2_height = 0
                                self.display_port1_name = ''
                                self.display_port2_name = ''
                                
                                

                                active_network_interfaces = run_command("ip --oneline link show up | awk -F ': |@' '!/<.*LOOPBACK.*>/ {print $2}'")
                                


                                # find /sys/devices -name "edid"
                                
                                try:
                                    #fbset_output = run_command('fbset')
                                    #if self.DEBUG:
                                    #    print("fbset output: " + str(fbset_output))
                                
                                    """
                                    if "No such file or directory" not in fbset_output:
                                        xrandr_output = run_command('DISPLAY=:0 xrandr')
                                        if ' connected primary (' in xrandr_output:
                                            self.display1_available = True
                                    
                                            if ' connected (' in xrandr_output:
                                                self.display2_available = True
                                    
                                        elif 'disconnected primary (' in xrandr_output and ' connected (' in xrandr_output:
                                            self.display2_available = True
                                
                                    
                                        # fbset is nice and backwards compatible with older versions of Candle
                                        fbset_output = run_command('fbset | grep \'mode "\'')
                                        if self.DEBUG:
                                            print("fbset_output: " + str(fbset_output))
        
                                        if 'mode "' in fbset_output and 'x' in fbset_output:
                                            if self.DEBUG:
                                                print("possibly display detected")
                                            #self.display1_available = True
            
                                            fbset_output = fbset_output.replace('mode "','')
                                            fbset_output = fbset_output.replace('"','')
                                            fbset_output_array = fbset_output.split('x')
                                            if len(fbset_output_array) == 2:
                                                self.display1_width = fbset_output_array[0]
                                                self.display1_height = fbset_output_array[1]
                                            if self.DEBUG:
                                                print("display1_width, display1_height: ", self.display1_width, self.display1_height)
                                
                                    """
                                
                                    has_a_display = False
                                    fb_result = run_command('ls /dev/fb*')
                                    if 'No such file or directory' in fb_result:
                                        pass
                                    elif fb_result.startswith('/dev/fb'):
                                        has_a_display = True
                                        
                                        
                                    if os.path.exists(self.boot_path + '/candle_hide_mouse_pointer.txt'):
                                        self.mouse_pointer_enabled = False
                                    else:
                                        self.mouse_pointer_enabled = True
                                    
                                    if os.path.exists(self.boot_path + '/candle_kiosk_disabled.txt'):
                                        self.kiosk_enabled = False
                                    else:
                                        self.kiosk_enabled = True
                                    

                                
                                    if os.path.isdir('/sys'):
                                
                                        # get HDMI port names
                                        display_port_names = run_command("DISPLAY=:0 xrandr | grep 'connected' | cut -d' ' -f1")
                                        if isinstance(display_port_names,str):
                                            if self.DEBUG:
                                                print("display_port_names: \n" + str(display_port_names))

                                            if has_a_display == True and (display_port_names == '' or "Can't open display" in display_port_names):
                                                self.display_port1_name = 'Display 1'
                                                if os.path.isfile('/usr/bin/fbset'):
                                                    resolution_check = str(run_command("fbset -s  | grep 'mode \"' -m 1")).strip().rstrip()
                                                    if resolution_check.startswith('mode') and 'x' in resolution_check:
                                                        resolution_check = resolution_check.replace('mode "','').replace('"','')
                                                        resolution_parts = resolution_check.split('x')
                                                        if self.DEBUG:
                                                            print("resolution_parts: " + str(resolution_parts))
                                                        if len(resolution_parts) == 2 and resolution_parts[0].isdigit() and resolution_parts[1].isdigit():
                                                            self.display1_width = int(resolution_parts[0])
                                                            self.display1_height = int(resolution_parts[1])
                                                            if self.DEBUG:
                                                                print("display1_width, display1_height: ", self.display1_width, self.display1_height)
                                                            if self.touchscreen_detected:
                                                                self.display_port1_name = 'Touch screen'

                                            else:
                                                display_port_names = display_port_names.splitlines()
                                        
                                                if len(display_port_names) > 0:
                                                    if len(str(display_port_names[0])) > 2:
                                                        self.display_port1_name = str(display_port_names[0])
                                                        [ self.display1_width, self.display1_height ] = self.get_hdmi_port_resolution(self.display_port1_name)
                                                        if self.DEBUG:
                                                            print("self.display1_width: " + str(self.display1_width))
                                                
                                                if len(display_port_names) > 1:
                                                    if len(str(display_port_names[1])) > 2:
                                                        self.display_port2_name = str(display_port_names[1])
                                                        [ self.display2_width, self.display2_height ] = self.get_hdmi_port_resolution(self.display_port2_name)
                                                        if self.DEBUG:
                                                            print("self.display2_width: " + str(self.display2_width))
                                                    
                                    
                                        connected_port_names = run_command("DISPLAY=:0 xrandr | grep ' connected'")
                                        if isinstance(connected_port_names,str) and "Can't open display" not in connected_port_names:
                                            for connected_port in connected_port_names.splitlines():
                                                # Lines look like "HDMI-2 connected 1920x1080+0+0 ...", so compare only the port name
                                                connected_port = connected_port.strip().split(' ')[0]
                                                if connected_port == self.display_port1_name:
                                                    self.display1_available = True
                                                if connected_port == self.display_port2_name:
                                                    self.display2_available = True
                                
                                        #subprocess.check_output
                                        xrand_verbose_check = run_command("DISPLAY=:0 xrandr --verbose")
                                        if isinstance(xrand_verbose_check,str) and "Can't open display" not in xrand_verbose_check:
                                            # Split the output into one section per port, so that each EDID is linked to the port it came from.
                                            # Previously the EDIDs were matched by position, so a single display on the second HDMI port
                                            # had its details attached to display 1, and then showed up as two displays.
                                            xrandr_port_sections = {}
                                            current_port_name = None
                                            for xrandr_line in str(xrand_verbose_check).splitlines():
                                                if len(xrandr_line) and not xrandr_line[0].isspace() and not xrandr_line.startswith('Screen'):
                                                    current_port_name = xrandr_line.split(' ')[0]
                                                    xrandr_port_sections[current_port_name] = ''
                                                if current_port_name != None:
                                                    xrandr_port_sections[current_port_name] += xrandr_line + '\n'
                                            
                                            for port_name, port_section in xrandr_port_sections.items():
                                                if port_name != self.display_port1_name and port_name != self.display_port2_name:
                                                    continue
                                                edids = pyedid.get_edid_from_xrandr_verbose(port_section)
                                                if self.DEBUG:
                                                    print("edids for port " + str(port_name) + ": " + str(edids))
                                                if len(edids) == 0:
                                                    continue
                                                try:
                                                    edid_details = str(pyedid.parse_edid(edids[0]))
                                                except Exception as ex:
                                                    print("could not parse EDID of port " + str(port_name) + ": " + str(ex))
                                                    continue
                                                if port_name == self.display_port1_name:
                                                    self.display1_details = edid_details
                                                else:
                                                    self.display2_details = edid_details
                                
                                
                                
                                        # Power management
                                        display1_power_management_output = run_command("DISPLAY=:0 xset -q | awk '/DPMS is/ {print $NF}'")
                                        if isinstance(display1_power_management_output,str) and "Can't open display" not in display1_power_management_output:
                                            if 'unable to open' in str(display1_power_management_output):
                                                #self.display1_available = False
                                                pass
                                            elif 'Disabled' in str(display1_power_management_output):
                                                self.display1_power = False
                                                self.display2_power = False
                                            else:
                                                self.display1_power = True
                                                self.display2_power = True
                                    
                                    
                                        self.detect_touchscreen()
                                
                                        self.find_display_rotation()
                                    
                                
                                    state = True
                                except Exception as ex:
                                    print("Error getting display info: " + str(ex))
                                    
                                
                                
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state,
                                          'has_a_display':has_a_display,
                                          'mouse_pointer_enabled':self.mouse_pointer_enabled,
                                          'kiosk_enabled':self.kiosk_enabled,
                                          'display_port1_name':self.display_port1_name,
                                          'display_port2_name':self.display_port2_name,
                                          'display1_available':self.display1_available,
                                          'display2_available':self.display2_available,
                                          'display1_name':self.display1_name,
                                          'display2_name':self.display2_name,
                                          'display1_details':self.display1_details,
                                          'display2_details':self.display2_details,
                                          'display1_rotation':self.display1_rotation,
                                          'display2_rotation':self.display2_rotation,
                                          'display1_width':self.display1_width,
                                          'display1_height':self.display1_height,
                                          'display2_width':self.display2_width,
                                          'display2_height':self.display2_height,
                                          'display1_power':self.display1_power,
                                          'display2_power':self.display2_power,
                                          'display_standby_delay':self.display_standby_delay,
                                          'rpi_display_backlight':self.rpi_display_backlight,
                                          'rpi_display_rotation':self.rpi_display_rotation,
                                          'touchscreen_detected':self.touchscreen_detected,
                                          'active_network_interfaces':active_network_interfaces
                                          }),
                                )
                            
                            
                            
                            # SHOW OR HIDE MOUSE POINTER
                            elif action == 'set_mouse_pointer':
                                
                                state = False
                                if self.exhibit_mode == False and 'mouse_pointer_enabled' in request.body:
                                    self.mouse_pointer_enabled = bool(request.body['mouse_pointer_enabled'])
                                    if self.mouse_pointer_enabled == True:
                                        os.system('sudo rm ' + str(self.boot_path) + '/candle_hide_mouse_pointer.txt')
                                    else:
                                        os.system('sudo touch ' + str(self.boot_path) + '/candle_hide_mouse_pointer.txt')
                                    
                                    state = True
                                    
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state}),
                                )
                            
                            
                            # ENABLE OR DISABLE KIOSK
                            elif action == 'set_kiosk_enabled':
                                state = False
                                if self.exhibit_mode == False and 'kiosk_enabled' in request.body:
                                    self.kiosk_enabled = bool(request.body['kiosk_enabled'])
                                    if self.kiosk_enabled == True:
                                        run_command('sudo rm ' + str(self.boot_path) + '/candle_kiosk_disabled.txt')
                                    else:
                                        run_command('sudo touch ' + str(self.boot_path) + '/candle_kiosk_disabled.txt')
                                    run_command('sudo systemctl restart candle_kiosk.service')
                                    state = True
                                    
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state,'kiosk_enabled':self.kiosk_enabled}),
                                )

                                
                            # DISPLAY ROTATION
                            elif action == 'set_display_rotation':
                                state = False
                                if self.exhibit_mode == False and 'display1_rotation' in request.body and 'display2_rotation' in request.body:
                                    self.display1_rotation = int(request.body['display1_rotation'])
                                    self.display2_rotation = int(request.body['display2_rotation'])
                                    if self.DEBUG:
                                        print("new display1 rotation: " + str(self.display1_rotation))
                                        print("new display2 rotation: " + str(self.display2_rotation))
                                    
                                    
                                    state = True
                                    self.apply_display_rotation()
                                        
                                        
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state}),
                                )
                                
                            
                            
                            # DISPLAY ROTATION
                            elif action == 'set_rpi_display_rotation':
                                state = False
                                if self.exhibit_mode == False and 'rpi_display_rotation' in request.body:
                                    if os.path.isdir('/sys'):
                                        self.rpi_display_rotation = int(request.body['rpi_display_rotation'])
                                    
                                    
                                        if self.DEBUG:
                                            print("new Rpi Display rotation: " + str(self.rpi_display_rotation))
                                    
                                        state = True
                                    
                                        if self.rpi_display_rotation == 0:
                                            os.system('sudo rm ' + str(self.rotate_display_path))
                                        else:
                                            os.system('sudo touch ' + str(self.rotate_display_path))
                                        
                                        # TODO: make changes to rotate official Rpi Display
                                    
                                    
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state}),
                                )
                                
                                
                                
                            
                            # DISPLAY POWER MANAGEMENT
                            elif action == 'set_display_power':
                                state = False
                                try:
                                    if self.exhibit_mode == False and os.path.isdir('/sys'):
                                        if 'display1_power' in request.body and 'display2_power' in request.body:
                                    
                                            self.persistent_data['display1_power'] = bool(request.body['display1_power'])
                                            self.persistent_data['display2_power'] = bool(request.body['display2_power'])
                                        
                                            if self.DEBUG:
                                                print("new display1 power management: " + str(self.persistent_data['display1_power']))
                                                print("new display2 power management: " + str(self.persistent_data['display2_power']))
                                    
                                            if self.persistent_data['display1_power'] == True or self.persistent_data['display2_power'] == True:
                                                # allow the screen to go into standby
                                                os.system('DISPLAY=:0 xset s on')
                                                os.system('DISPLAY=:0 xset dpms')
                                                os.system('DISPLAY=:0 xset s blank')
                                                os.system('DISPLAY=:0 xset dpms ' + str(self.display_standby_delay) + ' 0 0')
                                            else:
                                                # stay on
                                                os.system('DISPLAY=:0 xset s off')
                                                os.system('DISPLAY=:0 xset -dpms')
                                                os.system('DISPLAY=:0 xset s noblank')
                                                os.system('DISPLAY=:0 xset dpms 0 0 0')
                                            
                                            """
                                            if self.persistent_data['display2_power'] == True:
                                                # allow the screen to go into standby
                                                os.system('DISPLAY=:1 xset s on')
                                                os.system('DISPLAY=:1 xset dpms')
                                                os.system('DISPLAY=:1 xset s blank')
                                                os.system('DISPLAY=:1 xset dpms ' + str(self.display_standby_delay) + ' 0 0')
                                            else:
                                                # stay on
                                                os.system('DISPLAY=:1 xset s off')
                                                os.system('DISPLAY=:1 xset -dpms')
                                                os.system('DISPLAY=:1 xset s noblank')
                                                os.system('DISPLAY=:1 xset dpms 0 0 0')
                                            """
                                            
                                            if self.save_persistent_data():
                                                state = True
                                
                                except Exception as ex:
                                    print("Error saving/setting display power management preferences")
                                        
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state}),
                                )
                                
                                
                            # DISPLAY POWER MANAGEMENT
                            elif action == 'set_display_resolution':
                                state = False
                                try:
                                    
                                    if self.exhibit_mode == False and 'port' in request.body and 'resolution' in request.body:
                                        if os.path.isdir('/sys'):
                                            self.persistent_data['display_resolution_' + str(request.body['port'])] = str(request.body['resolution'])
                                            if self.save_persistent_data():
                                                state = True
                                
                                            self.set_display_resolutions()
                                
                                except Exception as ex:
                                    print("Error saving/setting display power management preferences")
                                        
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state}),
                                )
                                
                                
                            # Not currently used, and is now based on a list of lines in persistent_data instead, so would have to be rewritten
                            elif action == 'force_display_setting':
                                state = False
                                if 'width' in request.body and 'height' in request.body:
                                    if os.path.isdir('/sys'):
                                        intended_width = int(request.body['width'])
                                        intended_height = int(request.body['height'])
                                        if self.DEBUG:
                                            print("forcing display: " + str(intended_width) + "x" + str(intended_height))
                                        state = True
                                    
                                        if not "#candle_force_display" in self.config_txt:
                                            self.config_txt += "\n#candle_force_display_start\n#candle_force_display_end"
                                    
                                        new_display_settings = ""
                                    
                                    
                                        self.config_txt_lines = str(self.config_txt).splitlines()
                                        if "#candle_force_display_start" in self.config_txt_lines:
                                            for line in self.config_txt_lines:
                                                if line.startswith('#'):
                                                    continue
                                                if len(line) == 0:
                                                    continue
                                        
                                    
                                        # official raspberry pi touch screen: rpi-ft5406
                                    
                                        # backlight driver for official display:
                                        # dtoverlay=rpi-backlight
                                    
                                        """
                                        Name:   rpi-ft5406
                                        Info:   Official Raspberry Pi display touchscreen
                                        Load:   dtoverlay=rpi-ft5406,<param>=<val>
                                        Params: touchscreen-size-x      Touchscreen X resolution (default 800)
                                                touchscreen-size-y      Touchscreen Y resolution (default 600)
                                                touchscreen-inverted-x  Invert touchscreen X coordinates (default 0)
                                                touchscreen-inverted-y  Invert touchscreen Y coordinates (default 0)
                                                touchscreen-swapped-x-y Swap X and Y coordinates (default 0)
                                    
                                        """
                                        
                                        
                                        if new_display_settings != "":
                                            re.sub('#candle_force_display_start.*?#candle_force_display_end',new_display_settings,self.config_txt, flags=re.DOTALL)
                                    
                                            print("self.config_txt is now: \n\n" + str(self.config_txt) + "\n\n")
                                        
                                        
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state}),
                                )
                            
                            
                            
                            elif action == 'printer':
                                
                                if os.path.isdir(self.boot_path):
                                    if 'printing_allowed' in request.body:
                                    
                                        self.printing_allowed = bool(request.body['printing_allowed'])
                                        if self.DEBUG:
                                            print("printing_allowed changed to: " + str(self.printing_allowed))
                                        if self.printing_allowed == True:
                                            os.system('sudo rm ' + self.boot_path + '/candle_disable_printing.txt')
                                        else:
                                            os.system('sudo touch ' + self.boot_path + '/candle_disable_printing.txt')
                                            for printer_id in self.connected_printers:
                                                os.system("sudo lpadmin -x " + str(printer_id))
                                        
                                    if 'default_printer' in request.body:
                                        if self.DEBUG:
                                            print("Changing default printer to: " + str(request.body['default_printer']))
                                        self.persistent_data['default_printer'] = str(request.body['default_printer'])
                                    
                                    self.detect_printers()
                        
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':True, 
                                                      'connected_printers':self.connected_printers,
                                                      'printing_allowed':self.printing_allowed
                                                  }),
                                )
                            
                            
                            # Test speakers
                            elif action == 'test_speakers':
                                state = False
                                try:
                                    state = self.test_speakers()
                                except Exception as ex:
                                    print("Caught error doing speaker test: ", ex)
                                
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state}),
                                )
                                
                                
                            # Test microphone
                            elif action == 'test_microphone':
                                state = False
                                try:
                                    state = self.test_microphone()
                                except Exception as ex:
                                    print("Caught error doing microphone test: ", ex)
                                
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state}),
                                )
                                
                                
                            # Reinstall candle app store from Github
                            elif action == 'reinstall_app_store':
                                state = False
                                if self.exhibit_mode == False:
                                    state = self.reinstall_app_store()
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state}),
                                )
                                
                            elif action == 'install_cutting_edge_app_store':
                                state = False
                                if self.exhibit_mode == False:
                                    state = self.install_cutting_edge_app_store()
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state}),
                                )
                            
                            
                            # EXPAND USER PARTITION
                            elif action == 'expand_user_partition':
                                
                                if self.DEBUG:
                                    print("request to expand_user_partition")
                                state = False
                                if self.exhibit_mode == False:
                                    state = self.expand_user_partition()
                                
                                # because this reboots the system this will likely not be called
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({
                                          'state':state,
                                          'user_partition_expansion_failed': self.user_partition_expansion_failed,
                                      }),
                                )
                                
                                
                            # MANUAL UPDATE
                            elif action == 'manual_update':
                                if self.exhibit_mode == False and os.path.isdir(self.boot_path):
                                    
                                    if self.DEBUG:
                                        print("copying manual update script into position")
                                
                                    # Place the factory reset file in the correct location so that it will be activated at boot.
                                    #os.system('sudo cp ' + str(self.manual_update_script_path) + ' ' + str(self.actions_file_path))
                                    os.system('sudo touch ' + str(self.boot_path) + '/candle_rw_once.txt')
                                    os.system('sudo cp ' + str(self.manual_update_script_path) + ' ' + str(self.actions_file_path))
                                    
                                
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':'ok'}),
                                )
                                
                                
                            
                                
                                
                            
                                
                            # force a wifi rescan
                            elif action == 'rescan_wifi':
                                if self.DEBUG:
                                    print("power settings: in rescan_wifi")
                                #os.system('nmcli dev wifi list --rescan yes')
                                os.system('nmcli dev wifi rescan ifname wlan0')
                                os.system('nmcli dev wifi list ifname wlan0 | cat')
                                
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':True}),
                                )
                                
                            
                            # get current hotspot settings
                            elif action == 'get_hotspot_settings' or action == 'get_hotspot_connected_devices':
                                
                                #if self.performed_initial_wifi_scan == False:
                                    #self.performed_initial_wifi_scan = True
                                    #os.system('nmcli -t dev wifi list &')
                                    #os.system('nmcli dev wifi rescan ifname wlan0')
                                    #os.system('nmcli device wifi list ifname wlan0 &')
                                    
                                    #time.sleep(2)
                                
                                # Candle_hotspot
                                hotspot_state = str(run_command("nmcli c s Candle_hotspot | grep GENERAL.STATE: | awk '{print $2}'")).rstrip()
                                hotspot_ipv4_addresses = str(run_command("nmcli c s Candle_hotspot | grep IP4.ADDRESS | awk '{print $2}'")).rstrip()
                                hotspot_ipv6_addresses = str(run_command("nmcli c s Candle_hotspot | grep IP6.ADDRESS | awk '{print $2}'")).rstrip()
                                hotspot_band = str(run_command("nmcli c s Candle_hotspot | grep 802-11-wireless.band: | awk '{print $2}'")).rstrip()
                                hotspot_channel = str(run_command("nmcli c s Candle_hotspot | grep 802-11-wireless.channel: | awk '{print $2}'")).rstrip()
                                hotspot_isolation = str(run_command("nmcli c s Candle_hotspot | grep 802-11-wireless.ap-isolation: | awk '{print $2}'")).rstrip()
                                
                                hotspot_block_ip4_internet = os.path.exists(self.candle_hotspot_block_ip4_internet_path)
                                hotspot_block_ip6_internet = os.path.exists(self.candle_hotspot_block_ip6_internet_path)
                                hotspot_home_network_access = os.path.exists(self.candle_hotspot_home_network_access_path)

                                the_hotspot_password = ''
                                #if self.persistent_data['show_hotspot_password'] == True:
                                if self.show_hotspot_password and self.show_hotspot_password == True:
                                    the_hotspot_password = self.hotspot_password
                                
                                if action == 'get_hotspot_connected_devices':
                                    connected_hotspot_devices_according_to_arp = self.get_hotspot_arp(True)
                                else:
                                    connected_hotspot_devices_according_to_arp = self.get_hotspot_arp()
                                
                                def get_more_phone_info(usb_device_id):
                                    if self.DEBUG:
                                        print("in get_more_phone_info.  usb_device_id: " + str(usb_device_id))
                                    
                                    result = {'Device_ID':usb_device_id}
                                    
                                    try:
                                        
                                        result['IPv4_address'] = str(run_command("nmcli device show " + str(usb_device_id) + " | grep IP4.ADDRESS | awk '{print $2}'")).rstrip()
                                        result['IPv4_gateway'] = str(run_command("nmcli device show " + str(usb_device_id) + " | grep IP4.GATEWAY | awk '{print $2}'")).rstrip()
                                        result['IPv4_dns'] = str(run_command("nmcli device show " + str(usb_device_id) + " | grep IP4.DNS | awk '{print $2}'")).rstrip()
                                        
                                        result['IPv6_address'] = str(run_command("nmcli device show " + str(usb_device_id) + " | grep IP6.ADDRESS | awk '{print $2}'")).rstrip()
                                        result['IPv6_gateway'] = str(run_command("nmcli device show " + str(usb_device_id) + " | grep IP6.GATEWAY | awk '{print $2}'")).rstrip()
                                        result['IPv6_dns'] = str(run_command("nmcli device show " + str(usb_device_id) + " | grep IP6.DNS | awk '{print $2}'")).rstrip()
                                        
                                        phone_mac = str(run_command("ip link show " + str(usb_device_id) + " | grep link/ether | awk '{print $2}'")).rstrip()
                                        if valid_mac(phone_mac):
                                            result['MAC_address'] = phone_mac
                                            shorter_mac = phone_mac.replace(':','')
                                        
                                            usb_ids_raw = str(run_command(r"lsusb | sed -n 's/.*Bus \(.*\) ID.*/\1/p' | sed s/Device// | sed 's/\://g' | sed s/Device// | sed 's/  /\:/g'"))
                                            for usb_id in usb_ids_raw.splitlines():
                                                if self.DEBUG:
                                                    print("tethering: checking usb_id: -->" + str(usb_id) + "<--")
                                                if str(usb_id).startswith('0'):
                                                    mac_check = str(run_command('sudo lsusb -v -s ' + str(usb_id) + ' | grep ' + str(shorter_mac).upper()))
                                                    if self.DEBUG:
                                                        print("mac_check output: -->" + str(mac_check) + "<--")
                                                    if 'iMacAddress' in mac_check:
                                                        raw_phone_details = str(run_command("sudo lsusb -v -s " + str(usb_id) + " | grep -E 'idVendor|idProduct|iManufacturer|iProduct|iSerial'"))
                                                        for phone_line in raw_phone_details.splitlines():
                                                            phone_line_parts = phone_line.split()
                                                            if self.DEBUG:
                                                                print("phone_line_parts: " + str(phone_line_parts))
                                                            if len(phone_line_parts) >= 3:
                                                                result[ phone_line_parts[0] ] = str(' '.join(phone_line_parts[2:])).rstrip()
                                    
                                                            
                                        else:
                                            if self.DEBUG:
                                                print("Error, usb tethering: did not get valid mac from phone: -->" + str(phone_mac) + "<--")
                                    
                                    except Exception as ex:
                                        if self.DEBUG:
                                            print("caught error in get_more_phone_info: " + str(ex))
                                                            
                                    return result
                                    
                                
                                # USB tethering
                                usb0_tethering_info = str(run_command("ip link show usb0")).rstrip()
                                usb0_tethering_data = {}
                                if 'does not exist' in usb0_tethering_info:
                                    usb0_tethering_info = ""
                                else:
                                    usb0_tethering_data = get_more_phone_info('usb0')
                                    if 'state UP mode' in usb0_tethering_info:
                                        usb0_tethering_data['state'] = 'connected'
                                    else:
                                        usb0_tethering_data['state'] = 'disconnected'
                                
                                usb1_tethering_info = str(run_command("ip link show usb1")).rstrip()
                                usb1_tethering_data = {}
                                if 'does not exist' in usb1_tethering_info:
                                    usb1_tethering_info = ""
                                else:
                                    usb1_tethering_data = get_more_phone_info('usb1')
                                    if 'state UP mode' in usb1_tethering_info:
                                        usb1_tethering_data['state'] = 'connected'
                                    else:
                                        usb1_tethering_data['state'] = 'disconnected'


                                # Is the matter adapter installed?
                                matter_adapter_installed = os.path.exists(self.matter_adapter_path) # Matter cannot work if isolation is enabled
                                
                                
                                result = {
                                    'state':True,
                                    'hotspot_ssid':self.hotspot_ssid,
                                    'hotspot_password':the_hotspot_password,
                                    'hotspot_password_length':len(self.hotspot_password),
                                    'hotspot_connected_devices':connected_hotspot_devices_according_to_arp,
                                    'hotspot_enabled':self.hotspot_enabled,
                                    'hotspot_block_ip4_internet':hotspot_block_ip4_internet,
                                    'hotspot_block_ip6_internet':hotspot_block_ip6_internet,
                                    'hotspot_home_network_access':hotspot_home_network_access,
                                    'hotspot':{
                                        'state':hotspot_state,
                                        'ipv4_address':hotspot_ipv4_addresses,
                                        'ipv6_addresses':hotspot_ipv6_addresses,
                                        'band':hotspot_band,
                                        'channel':hotspot_channel,
                                        'isolation':hotspot_isolation,
                                    },
                                    'usb0_tethering_info':usb0_tethering_info,
                                    'usb0_tethering_data':usb0_tethering_data,
                                    'usb1_tethering_info':usb1_tethering_info,
                                    'usb1_tethering_data':usb1_tethering_data,
                                    'usb_gadget_mode_enabled':self.usb_gadget_mode_enabled,
                                    'usb_gadget_mode_auto_connect':self.persistent_data['usb_gadget_mode_auto_connect'],
                                    'usb_gadget_mode_info':self.usb_gadget_mode_info,
                                    'matter_adapter_installed':matter_adapter_installed,
                                }
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps(result),
                                )
                                
                            
                                
                            # enable or disable the hotspot
                            elif action == 'set_hotspot_enabled':
                                state = False
                                if self.exhibit_mode == False and 'enabled' in request.body:
                                    self.hotspot_enabled = bool(request.body['enabled'])
                                    if self.hotspot_enabled:
                                        if self.DEBUG:
                                            print("enabling candle hotspot")
                                        os.system('sudo touch ' + str(self.candle_hotspot_file_path))
                                        os.system('nmcli connection up Candle_hotspot')
                                        os.system('nmcli connection modify Candle_hotspot autoconnect yes')
                                        
                                        state = True
                                    else:
                                        # don't disable the hotspot if there are no remaining network connections
                                        # TODO could also check if a touch screen is connected, in which case that can still be used to govern access.
                                        active_connections = run_command("nmcli -t connection show --active | grep -v 'Candle_hotspot' | grep -v 'loopback:lo'") # filter out the hotspot and lo interfaces
                                        if active_connections != None:
                                            if isinstance(active_connections,str) and len(str(active_connections).strip()) > 10:
                                                if self.DEBUG:
                                                    print("disabling candle hotspot")
                                                os.system('sudo rm ' + str(self.candle_hotspot_file_path))
                                                os.system('nmcli connection down Candle_hotspot')
                                                os.system('nmcli connection modify Candle_hotspot autoconnect no')
                                                os.system('nmcli device set uap0 managed false')
                                                os.system('sudo pkill dnsmasq')
                                                state = True
                                            else:
                                                if self.DEBUG:
                                                    print("error, not disabling Hotspot: no other connection would remain. ")
                                                #self.send_pairing_prompt("Create another network connection first")
                                        else:
                                            if self.DEBUG:
                                                print("\nERROR, not disabling Hotspot: no remaining connections. ")
                                            
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state}),
                                )
                                
                            
                            # select 2.4 or 5ghz mode
                            elif action == 'set_hotspot_band':
                                state = False
                                if self.exhibit_mode == False and 'band' in request.body:
                                    self.hotspot_band_5G = bool(request.body['band'])
                                    if self.hotspot_band_5G == True:
                                        if self.DEBUG:
                                            print("Selecting candle hotspot 5Ghz frequency")
                                        os.system('sudo touch ' + str(self.candle_hotspot_5G_file_path))
                                        if os.path.isfile(self.candle_hotspot_file_path):
                                            os.system('nmcli connection down Candle_hotspot')
                                            os.system('nmcli connection modify Candle_hotspot 802-11-wireless.band a 802-11-wireless.channel 44')
                                            os.system('nmcli connection up Candle_hotspot')
                                        else:
                                            os.system('nmcli connection modify Candle_hotspot 802-11-wireless.band a 802-11-wireless.channel 44')
                                        state = True
                                    elif os.path.isfile(self.candle_hotspot_5G_file_path):
                                        os.system('sudo rm ' + str(self.candle_hotspot_5G_file_path))
                                        if os.path.isfile(self.candle_hotspot_file_path):
                                            os.system('nmcli connection down Candle_hotspot')
                                            os.system('nmcli connection modify Candle_hotspot 802-11-wireless.band bg 802-11-wireless.channel 1')
                                            os.system('nmcli connection up Candle_hotspot')
                                        else:
                                            os.system('nmcli connection modify Candle_hotspot 802-11-wireless.band bg 802-11-wireless.channel 1')
                                        state = True
                                            
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state}),
                                )
                            
                            
                            # Update hotspot password
                            elif action == 'set_hotspot_ssid':
                                state = False
                                if 'ssid' in request.body:
                                    new_ssid = str(request.body['ssid'])
                                    if len(new_ssid) > 3 and len(new_ssid) < 32:
                                        self.hotspot_ssid = new_ssid
                                        os.system('printf "%s\\n" ' + shlex.quote(new_ssid) + ' | sudo tee ' + str(self.candle_hotspot_ssid_file_path))
                                        #os.system('nmcli con modify Candle_hotspot wifi-sec.key-mgmt sae wifi-sec.psk "' + str(new_password) + '"')
                                        if os.path.isfile(self.candle_hotspot_file_path):
                                            os.system('nmcli con down Candle_hotspot; nmcli con modify Candle_hotspot ssid ' + shlex.quote(new_ssid) + '; nmcli con up Candle_hotspot')
                                        else:
                                            os.system('nmcli con down Candle_hotspot; nmcli con modify Candle_hotspot ssid ' + shlex.quote(new_ssid))
                                        state = True
                                
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state}),
                                )


                            # Update hotspot internet blocking
                            elif action == 'set_hotspot_block':
                                state = False
                                if 'block_ip4_internet' in request.body:
                                    block_ip4 = bool(request.body['block_ip4_internet'])
                                    if self.DEBUG:
                                        print("block_ip4: ", block_ip4)
                                    if block_ip4 == True:
                                        os.system('sudo touch ' + str(self.candle_hotspot_block_ip4_internet_path))
                                        os.system('sudo sysctl -w net.ipv4.ip_forward=0')
                                        if self.DEBUG:
                                            print("block_ip4: touched file: ", str(self.candle_hotspot_block_ip4_internet_path))
                                    elif os.path.exists(self.candle_hotspot_block_ip4_internet_path):
                                        os.system('sudo rm ' + str(self.candle_hotspot_block_ip4_internet_path))
                                        os.system('sudo sysctl -w net.ipv4.ip_forward=1')
                                        if self.DEBUG:
                                            print("block_ip4: removed file: ", str(self.candle_hotspot_block_ip4_internet_path))
                                    else:
                                        if self.DEBUG:
                                            print("block_ip4: file already removed: ", str(self.candle_hotspot_block_ip4_internet_path))
                                        os.system('sudo sysctl -w net.ipv4.ip_forward=1')
                                    state = True

                                if 'block_ip6_internet' in request.body:
                                    block_ip6 = bool(request.body['block_ip6_internet'])
                                    if self.DEBUG:
                                        print("block_ip6: ", block_ip6)
                                    if block_ip6 == True:
                                        os.system('sudo touch ' + str(self.candle_hotspot_block_ip6_internet_path))
                                        os.system('sudo sysctl -w net.ipv6.conf.all.forwarding=0')
                                    elif os.path.exists(self.candle_hotspot_block_ip6_internet_path):
                                        os.system('sudo rm ' + str(self.candle_hotspot_block_ip6_internet_path))
                                        os.system('sudo sysctl -w net.ipv6.conf.all.forwarding=1')
                                    state = True
                                
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state}),
                                )


                            # Update hotspot home network access
                            elif action == 'set_home_network_access':
                                state = False
                                if 'home_network_access' in request.body:
                                    allow_home_network_access = bool(request.body['home_network_access'])
                                    if self.DEBUG:
                                        print("allow_home_network_access: ", allow_home_network_access)
                                    if allow_home_network_access == True:
                                        if not os.path.exists(self.candle_hotspot_home_network_access_path):
                                            os.system('sudo touch ' + str(self.candle_hotspot_home_network_access_path))
                                            os.system('sudo pkill -f dnsmasq ')
                                            if self.DEBUG:
                                                print("home_network_access: touched file: ", str(self.candle_hotspot_home_network_access_path))
                                        else:
                                            if self.DEBUG:
                                                print("home_network_access: file already exists: ", str(self.candle_hotspot_home_network_access_path))
                                    elif os.path.exists(self.candle_hotspot_home_network_access_path):
                                        os.system('sudo rm ' + str(self.candle_hotspot_home_network_access_path))
                                        os.system('sudo pkill -f dnsmasq ')
                                        if self.DEBUG:
                                            print("home_network_access: removed file: ", str(self.candle_hotspot_home_network_access_path))
                                    else:
                                        if self.DEBUG:
                                            print("home_network_access: file already removed: ", str(self.candle_hotspot_home_network_access_path))
                                    state = True

                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state}),
                                )
                            
                                
                            # Update hotspot password
                            elif action == 'set_hotspot_password':
                                state = False
                                if 'password' in request.body:
                                    new_password = str(request.body['password'])
                                    if len(new_password) > 7 and len(new_password) < 64:
                                        self.hotspot_password = new_password
                                        os.system('printf "%s\\n" ' + shlex.quote(new_password) + ' | sudo tee ' + str(self.candle_hotspot_password_file_path))
                                        #os.system('nmcli con modify Candle_hotspot wifi-sec.key-mgmt sae wifi-sec.psk "' + str(new_password) + '"')
                                        os.system('nmcli con modify Candle_hotspot wifi-sec.psk ' + shlex.quote(new_password))
                                        
                                        state = True
                                
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state}),
                                )
                            
                            
                            # Update hotspot password
                            elif action == 'get_hotspot_password':
                                state = False
                                current_hotspot_password = ''
                                try:
                                    if os.path.exists(self.candle_hotspot_password_file_path):
                                        with open(self.candle_hotspot_password_file_path, "r") as file:
                                            current_hotspot_password = str(file.read()).rstrip()
                                            state = True
                                except Exception as ex:
                                    if self.DEBUG:
                                        print("get_hotspot_password: caught error reading current hotspot password from file: " + str(ex))
                                    
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state,'value':current_hotspot_password}),
                                )
                            
                            
                            
                            
                            # enable or disable USB gadget mode
                            # NOT USED (but still installed). Turned out to not work on normal Raspberry Pi's.
                            #elif action == 'set_usb_gadget_mode':
                            #    state = False
                            #    if 'enabled' in request.body:
                            #        
                            #        self.persistent_data['usb_gadget_mode_enabled'] = bool(request.body['enabled'])
                            #        self.save_persistent_data()
                            #        
                            #        if self.persistent_data['usb_gadget_mode_enabled']:
                            #            if self.DEBUG:
                            #                print("enabling USB gadget mode")
                            #            os.system('sudo rpi-usb-gadget on')
                            #        else:
                            #            if self.DEBUG:
                            #                print("disabling USB gadget mode")
                            #            os.system('sudo rpi-usb-gadget off')
                            #        
                            #        state = True
                            #                
                            #    return APIResponse(
                            #      status=200,
                            #      content_type='application/json',
                            #      content=json.dumps({'state':state}),
                            #    )
                            
                            
                            
                            
                                
                            # OLD SCHOOL SYSTEM UPDATE 
                            elif action == 'start_system_update':
                                self.system_update_in_progress = False
                                if os.path.isdir(self.boot_path):
                                    if self.system_update_error_detected:
                                        os.system('sudo pkill -f create_latest_candle')
                                        self.system_update_error_detected = False
                                
                                    try:
                                        state = False
                                
                                        # TODO: check if there is enough disk space. This could actually be done client side
                                
                                        if 'cutting_edge' in request.body:
                                            if request.body['cutting_edge'] == True:
                                                os.system('sudo touch ' + str(self.boot_path) + '/candle_cutting_edge.txt')
                                                if self.DEBUG:
                                                    print("created candle_cutting_edge.txt file")
                                            else:
                                                if os.path.isfile(self.boot_path + '/candle_cutting_edge.txt'):
                                                    os.system('sudo rm ' + str(self.boot_path) + '/candle_cutting_edge.txt')
                                                    if self.DEBUG:
                                                        print("removed candle_cutting_edge.txt file from boot partition")
                                
                                
                                        if self.DEBUG:
                                            print("copying system update script into position")
                                
                                        live_update = False
                                        if 'live_update' in request.body:
                                            if request.body['live_update'] == True:
                                                live_update = True
                                
                                        if live_update and os.path.isdir('/ro'):
                                    
                                            # Check if script isn't already running
                                            already_running_check = run_command('ps aux | grep -q live_system_update')
                                            if not "live_system_update.sh" in already_running_check:
                                    
                                    
                                                if os.path.isfile( str(self.live_system_update_script_path) ):
                                                    if self.DEBUG:
                                                        print("removing old live update script first")
                                                    os.system('rm ' + str(self.live_system_update_script_path))    
                                    
                                                os.system('wget https://raw.githubusercontent.com/createcandle/install-scripts/main/live_system_update.sh -O ' + str(self.live_system_update_script_path))
                                    
                                                if os.path.isfile( str(self.live_system_update_script_path) ):
                                                    if self.live_update_attempted == False:
                                                        if self.DEBUG:
                                                            print("Attempting a live update")
                                                        state = True
                                                        self.system_update_in_progress = True
                                                        os.system('cat ' + str(self.live_system_update_script_path) + ' | sudo REBOOT_WHEN_DONE=yes bash &')
                                                    else:
                                                        if self.DEBUG:
                                                            print("Error. cannot run two live updates in a row.")
                                        
                                                    self.live_update_attempted = True
                                        
                                                else:
                                                    if self.DEBUG:
                                                        print("ERROR, live update script failed to download")
                                            else:
                                                if self.DEBUG:
                                                    print("Scripts seems to be running already, aborting")
                                
                                        else:
                                            if self.DEBUG:
                                                print("Attempting a reboot-update")
                                            # Place the factory reset file in the correct location so that it will be activated at boot.
                                            #os.system('sudo cp ' + str(self.manual_update_script_path) + ' ' + str(self.actions_file_path))
                                            if not os.path.isdir('/ro') and self.old_overlay_active == False:
                                            
                                                if os.path.isfile(self.boot_path + '/candle_cutting_edge.txt'):
                                                    os.system('wget https://raw.githubusercontent.com/createcandle/install-scripts/main/create_latest_candle_dev.sh -O ' + str(self.system_update_script_path))
                                                else:
                                                    os.system('wget https://raw.githubusercontent.com/createcandle/install-scripts/main/create_latest_candle.sh -O ' + str(self.system_update_script_path))
                                            
                                                if os.path.isfile(self.system_update_script_path):
                                                    if self.DEBUG:
                                                        print("system update script successfully downloaded to data dir")
                                                
                                                    use_post_bootup = False # temporarily disabling this; how to get environment variables in there?
                                                    if self.post_bootup_actions_supported and use_post_bootup == True:
                                                
                                                        # After the reboot, start the script automatically by the system. This is preferable to python running the script.
                                                    
                                                        if os.path.isfile(str(self.post_actions_file_path)):
                                                            if self.DEBUG:
                                                                print("warning, a post bootup actions script was already in place. Deleting it first.")
                                                            os.system('sudo rm ' + str(self.post_actions_file_path) )
                                                
                                                        move_command = 'sudo mv -f ' + str(self.system_update_script_path) + ' ' + str(self.post_actions_file_path)
                                                        if self.DEBUG:
                                                            print("post actions move command: " + str(move_command))
                                                        os.system(move_command)
                                        
                                                        if os.path.isfile( str(self.post_actions_file_path)):
                                                        
                                                            os.system('sudo touch ' + str(self.boot_path) + '/candle_rw_once.txt')
                                                        
                                                            if self.old_overlay_active:
                                                                if self.DEBUG:
                                                                    print("disabling old raspi-config overlay system")
                                                                os.system('sudo raspi-config nonint disable_bootro')
                                                                os.system('sudo raspi-config nonint disable_overlayfs')
                                                        
                                                            #os.system('sudo reboot')
                                            
                                                            #raspi-config nonint disable_bootro
                                                            #raspi-config nonint enable_overlayfs
                                                            #raspi-config nonint disable_bootro
                                            
                                                            #os.system('sudo touch /boot/bootup_actions_non_blocking.txt')
                                                        
                                                        
                                                            state = True
                                                            #os.system('( sleep 5 ; sudo reboot ) & ')
                                                        else:
                                                            if self.DEBUG:
                                                                print("Error, move command failed")
                                                
                                                
                                                    # If the system does not support post-bootup actions, then we need to get creative.
                                                    # - user must disable read-only FS first
                                                    # - after a reboot Python will run the script. Not optimal, since if python/gateway stops, the update scripts stops too.
                                                    else:
                                                    
                                                        os.system('sudo chmod +x ' + str(self.system_update_script_path))
                                                
                                                        self.system_update_in_progress = True
                                                        state = True
                                                
                                                        env = {
                                                            **os.environ,
                                                            "SKIP_PARTITIONS": "yes",
                                                            "STOP_EARLY":"yes",
                                                            "REBOOT_WHEN_DONE":"yes"
                                                        }
                                                    
                                                        subprocess.Popen('cat ' + str(self.system_update_script_path) + ' | sudo SKIP_PARTITIONS=yes STOP_EARLY=yes REBOOT_WHEN_DONE=yes bash', shell=True, env=env)
                                                
                                                    #start_command = 'cat ' + str(self.system_update_script_path) + ' | sudo SKIP_PARTITIONS=yes STOP_EARLY=yes REBOOT_WHEN_DONE=yes bash &'
                                                    #curl -sSl https://raw.githubusercontent.com/createcandle/install-scripts/main/create_latest_candle.sh | sudo SKIP_PARTITIONS=yes STOP_EARLY=yes REBOOT_WHEN_DONE=yes bash
                                                
                                                    
                                                else:
                                                    if self.DEBUG:
                                                        print("ERROR, download of update script failed")
                                                
                                            else:
                                                if self.DEBUG:
                                                    print("ERROR, overlay is still active?")
                                                
                                            
                                    except Exception as ex:
                                        print("Api: error in handling start_system_upate: " + str(ex))
                                    
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state,'live_update':live_update}),
                                )
                                
                                
                                
                            # /poll 
                            # DEPRECATED, was used for updating through an update script
                            elif action == 'poll':
                                if self.DEBUG:
                                    print("handling poll action")
                                
                                dmesg_lines = ""
                                try:
                                    if self.system_update_in_progress:
                                        
                                        self.check_update_processes()
                                        
                                        dmesg_output = run_command("dmesg --level=err,warn | grep Candle")
                                        if dmesg_output != None:
                                            if dmesg_output != "":
                                                for line in str(dmesg_output).splitlines():
                                                    if "starting update" in line:
                                                        dmesg_lines = line + "\n"
                                                    else:
                                                        line = line[line.find(']'):]
                                                        line = line.replace("Candle:","")
                                                        dmesg_lines += line + "\n"
                                                        
                                                    #if self.DEBUG:
                                                    #    print(line)
                                                        
                                                if "ERROR" in dmesg_lines:
                                                    self.system_update_error_detected = True        
                                                else:
                                                    self.system_update_error_detected = False
                                        
                                except Exception as ex:
                                    if self.DEBUG:
                                        print("caught error getting system update dmsg output: " + str(ex))
                                
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':'ok',
                                                      'dmesg':dmesg_lines, 
                                                      'system_update_in_progress':self.system_update_in_progress,
                                                      'ro_exists':self.ro_exists,
                                                      'old_overlay_active':self.old_overlay_active,
                                                      'user_partition_expansion_failed': self.user_partition_expansion_failed,
                                                  }),
                                )
                                
                                
                            # used while updating the recovery partition and installing a system update via the recovery partition
                            elif action == 'recovery_poll':
                                if self.DEBUG:
                                    print("handling recovery_poll action. self.busy_updating_recovery: " + str(self.busy_updating_recovery))
                                
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':'ok',
                                                      'busy_updating_recovery':self.busy_updating_recovery,
                                                      'updating_recovery_failed':self.updating_recovery_failed,
                                                      'allow_update_via_recovery':self.allow_update_via_recovery
                                                  }),
                                )
                                
                                
                                
                            # Switch to recovery partition
                            elif action == 'switch_to_recovery':
                                if self.DEBUG:
                                    print("handling switch_to_recovery action")
                                
                                state = False
                                if self.exhibit_mode == False:
                                    state = self.switch_to_recovery()
                                
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state}),
                                )
                                
                                
                            
                            # Check if any Candle system files are missing
                            elif action == 'files_check':
                                if self.DEBUG:
                                    print("handling files check")
                                
                                files_check_output = "An error occurred"
                                try:
                                    if os.path.isfile(self.home_path + '/candle/files_check.sh'):
                                        files_check_output = run_command(self.home_path + "/candle/files_check.sh")
                                    else:
                                        files_check_output = "Not supported by this older Candle version."
                                        
                                except Exception as ex:
                                    print("Error getting files check output: " + str(ex))
                                
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':'ok','files_check_output':files_check_output}),
                                )
                                
                            
                            # Get information on running applications
                            elif action == 'get_command_output':
                                if self.DEBUG:
                                    print("handling get_command_output")
                                
                                command_output = ''
                                
                                if request.body['command'] and isinstance(request.body['command'],str):
                                    if request.body['command'] == 'pstree':
                                        command_output = run_command("pstree -t -c -a -n")
                                        
                                    elif request.body['command'] == 'memory_use':
                                        #command_output = run_command(r'ps -eo vsz,cmd --sort=-vsz | grep -v "   0 \["')
                                        pre_command = r"ps -eo size,pid,user,command --sort -size | awk '"
                                        awk_command = r'{ hr=$1/1024 ; printf("%13.2f Mb ",hr) } { for ( x=4 ; x<=NF ; x++ ) { printf("%s ",$x) } print "" }'
                                        awk_command = awk_command + "'"
                                        post_command = r'| cut -d "" -f2 | cut -d "-" -f1'
                                        complete_memory_command = pre_command + awk_command + post_command
                                        #mem_command = r'ps -eo size,pid,user,command --sort -size | awk '{ hr=$1/1024 ; printf("%13.2f Mb ",hr) } { for ( x=4 ; x<=NF ; x++ ) { printf("%s ",$x) } print "" }' | cut -d "" -f2 | cut -d "-" -f1'
                                        #print("complete_memory_command: \n", complete_memory_command)
                                        #print(run_command(complete_memory_command))
                                        command_output = run_command(complete_memory_command)
                                        #command_output = run_command(r'ps -eo size,pid,user,command --sort -size | awk \\\'{ hr=$1/1024 ; printf("%13.2f Mb ",hr) } { for ( x=4 ; x<=NF ; x++ ) { printf("%s ",$x) } print "" }\\\' | cut -d "" -f2 | cut -d "-" -f1')
                                        
                                        """
                                        if isinstance(command_output,str):
                                            friendly_bytes_output = 'Memory  Command\n\n'
                                            for line in command_output.splitlines():
                                                raw_bytes = line.split()[0]
                                                if raw_bytes.isdigit():
                                                    if self.DEBUG:
                                                        print("raw line: " + str(line))
                                                        friendly_bytes_output = friendly_bytes_output + line + '\n'
                                                        print("raw_bytes: " + str(raw_bytes))
                                                    raw_bytes = int(raw_bytes)
                                                    # voco uses 1461133072
                                                    friendly_bytes = ''
                                                    if raw_bytes > 1000000:
                                                        friendly_bytes = str(round(int(raw_bytes) / 1000000)) + ' MB'
                                                    elif raw_bytes > 1000:
                                                        friendly_bytes = str(round(int(raw_bytes) / 1000)) + ' kb'
                                                    else:
                                                        friendly_bytes = str(kilobyte) + ' b'
                                                        
                                                    while len(str(friendly_bytes)) < 7:
                                                        friendly_bytes = ' ' + str(friendly_bytes)
                                                    while len(str(friendly_bytes)) < 10:
                                                        friendly_bytes = str(friendly_bytes) + ' '
                                                        
                                                    if self.DEBUG:
                                                        print("-> friendly_bytes: " + str(friendly_bytes))
                                                    friendly_bytes_output = friendly_bytes_output + line.replace(str(raw_bytes), str(friendly_bytes)) + '\n'
                                            command_output = str(friendly_bytes_output)
                                        """
                                            
                                            
                                        
                                            
                                        
                                
                                if isinstance(command_output,str) and command_output != '':
                                    command_output = command_output.replace('python3 ','')
                                    command_output = command_output.replace(self.home_path + '/.webthings/','')
                                    command_output = command_output.replace('/main.py','')
                                    command_output = command_output.replace('/usr/lib/','')
                                    command_output = command_output.replace('/usr/bin/','')
                                    command_output = command_output.replace('/usr/sbin/','')
                                    command_output = command_output.replace(self.home_path + '/webthings/gateway/','')
                                    command_output = command_output.replace(self.home_path + '/','')
                                    command_output = command_output.replace(' --mqtt-username candle --mqtt-password smarthome','')
                                    command_output = command_output.replace('node build/app.js','CANDLE CONTROLLER')
                                            
                                            
                                if os.path.exists('/rw/upper') and request.body['command'] and isinstance(request.body['command'],str) and request.body['command'] == 'memory_use':
                                    upper_overlay_command_output = run_command('sudo du -h /rw/upper')
                                    if isinstance(upper_overlay_command_output,str) and upper_overlay_command_output != '':
                                        command_output = str(command_output) + "\n\n\nFILE SYSTEM CHANGES IN MEMORY:\n" + str(upper_overlay_command_output)
                                            
                                
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':True,'output':command_output}),
                                )
                            
                            
                            
                            # Called when the user opens the update page
                            elif action == 'update_init':
                                if self.DEBUG:
                                    print("API: in update_init")
                                
                                state = True
                                
                                self.check_ethernet_connected()
                                
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state,
                                                      'bits':self.bits,
                                                      
                                                      'candle_version':self.candle_version,
                                                      'candle_original_version':self.candle_original_version,
                                                      
                                                      'bootup_actions_failed':self.bootup_actions_failed,
                                                      'files_check_exists':self.files_check_exists,
                                                      'ro_exists':self.ro_exists,
                                                      'old_overlay_active':self.old_overlay_active,
                                                      'post_bootup_actions_supported':self.post_bootup_actions_supported,
                                                      'update_needs_two_reboots':self.update_needs_two_reboots,
                                                      
                                                      'recovery_partition_exists':self.recovery_partition_exists,
                                                      'recovery_version':self.recovery_version,
                                                      'alt_candle_version':self.alt_candle_version,
                                                      'latest_recovery_version':self.latest_recovery_version,
                                                      'allow_update_via_recovery':self.allow_update_via_recovery,
                                                      'busy_updating_recovery':self.busy_updating_recovery,
                                                      'ethernet_connected':self.ethernet_connected,
                                                      'updating_recovery_failed':self.updating_recovery_failed,
                                                      
                                                      'system_update_in_progress':self.system_update_in_progress,
                                                      'user_partition_free_disk_space':self.user_partition_free_disk_space,
                                                      'total_memory': self.total_memory
                                                  }),
                                )
                            
                            
                            
                            # Called when the user opens the backup page
                            elif action == 'backup_init':
                                if self.DEBUG:
                                    print("API: in backup_init")
                                
                                state = True
                                
                                self.update_backup_info()
                                
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state,
                                                      'backup_exists':self.backup_file_exists,
                                                      'restore_exists':self.restore_file_exists, 
                                                      'disk_usage':self.disk_usage,
                                                      'photo_frame_installed':self.photo_frame_installed,
                                                      'log_size':int(self.log_size),
                                                      'photos_size':int(self.photos_size),
                                                      'uploads_size':int(self.uploads_size),
                                                      'addon_backups':self.addon_backups,
                                                      'safe_mode_is_active':self.safe_mode_is_active,
                                                      'bits':self.bits
                                                  }),
                                )
                                
                                
                                
                            elif action == 'create_backup':
                                if self.DEBUG:
                                    print("API: in create_backup")
                                state = False
                                try:
                                    if self.exhibit_mode == False:
                                        if 'backup_more' in request.body:
                                            self.backup_more = bool(request.body['backup_more'])
                                    
                                        backup_result = self.backup()
                                        if self.DEBUG:
                                            print("backup result: " + str(backup_result))
                                        if backup_result:
                                            state = True
                                        
                                except Exception as ex:
                                    print("Error creating backup: " + str(ex))
                                    state = False
                                    
                                self.update_backup_info()
                                    
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state,
                                                      'backup_exists':self.backup_file_exists,
                                                      'restore_exists':self.restore_file_exists,
                                                      'disk_usage':self.disk_usage,
                                                      'logs_failed':self.backup_logs_failed,
                                                      'photos_failed':self.backup_photos_failed
                                                  }),
                                )
                                
                                
                                
                            elif action == 'unlink_backup_download_dir':
                                state = False
                                if os.path.isdir(self.backup_download_dir):
                                    os.system('unlink ' + self.backup_download_dir) # remove symlink, so the backup files can not longer be downloaded
                                    if self.DEBUG:
                                        print("removed symlink")
                                    state = True
                            
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state}),
                                )
                            
                            
                            
                            elif action == 'anonymous_mqtt':
                                state = False
                                allow_anonymous_mqtt = False
                                if self.exhibit_mode == False:
                                    if os.path.isfile(str(self.mosquitto_conf_file_path)):
                                    
                                        if 'allow_anonymous_mqtt' in request.body:
                                             if bool(request.body['allow_anonymous_mqtt']) == True:
                                                 allow_anonymous_mqtt = "true"
                                                 if self.DEBUG:
                                                     print("set allow_anonymous_mqtt to true")
                                
                                        # sed -i 's/allow_anonymous false/allow_anonymous true/' /home/pi/.webthings/etc/mosquitto/mosquitto.conf
                                        if allow_anonymous_mqtt:
                                            os.system("sudo sed -i 's/allow_anonymous false/allow_anonymous true/' " + str(self.mosquitto_conf_file_path))
                                        else:
                                            os.system("sudo sed -i 's/allow_anonymous true/allow_anonymous false/' " + str(self.mosquitto_conf_file_path))
                                    
                                        if self.DEBUG:
                                            print("restarting mosquitto")
                                        os.system('sudo systemctl restart mosquitto.service')
                                        state = True
                                        
                                    self.allow_anonymous_mqtt = allow_anonymous_mqtt
                            
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state}),
                                )
                            
                            
                            elif action == 'set_ssh_state':
                                state = False
                                if self.DEBUG:
                                    print("API got set_ssh_state request")
                                
                                if self.exhibit_mode == False and 'state' in request.body and os.path.isdir(str(self.boot_path)):
                                    if bool(request.body['state']) == True:
                                        os.system('sudo touch ' + str(self.boot_path) + '/candle_ssh.txt')
                                    elif os.path.isfile(str(self.boot_path) + '/candle_ssh.txt'):
                                        os.system('sudo rm ' + str(self.boot_path) + '/candle_ssh.txt')
                                    state = True
                                
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state}),
                                )
                            
                            
                            
                            
                            elif action == 'get_stats':
                                self.attached_devices = []
                                free_memory = '?'
                                extra_usb_power = False
                                system_warnings = ''
                                if os.path.isdir('/sys'):
                                    
                                    try:
                                    
                                        # written kbytes to sd card
                                        #self.sd_card_written_kbytes = int(run_command("cat /sys/fs/ext4/mmcblk0p4/lifetime_write_kbytes"))
                                        self.sd_card_written_kbytes = run_command('sudo dumpe2fs /dev/mmcblk0p4 | grep "Lifetime writes:"')
                                        self.sd_card_written_kbytes = self.sd_card_written_kbytes.replace('Lifetime writes:','')
                                        self.sd_card_written_kbytes = self.sd_card_written_kbytes.strip()
                                    
                                        if self.DEBUG:
                                            print("debug: sd_card_written_kbytes: " + str(self.sd_card_written_kbytes))
                                        
                                        # check free memory
                                        free_memory = subprocess.check_output(['grep','^MemFree','/proc/meminfo'])
                                        free_memory = free_memory.decode('utf-8')
                                        free_memory = int( int(''.join(filter(str.isdigit, free_memory))) / 1000)
                                        if self.DEBUG:
                                            print("debug: free_memory: " + str(free_memory))
                                    
                                        # Check available memory
                                        available_memory = subprocess.check_output("free | grep Mem:", shell=True)
                                        available_memory = available_memory.decode('utf-8')
                                        available_memory_parts = available_memory.split()
                                        available_memory = available_memory_parts[-1]
                                        available_memory = int( int(''.join(filter(str.isdigit, available_memory))) / 1000)
                                        if self.DEBUG:
                                            print("debug: available_memory: " + str(available_memory))
                                    
                                        if self.DEBUG:
                                            print("debug: total_memory: " + str(self.total_memory))
                                    
                                        self.update_backup_info()
                                    
                                    except Exception as ex:
                                        print("caught error checking free memory: " + str(ex))
                                
                                    # check if power supply is strong enough (lwo voltage)
                                    try:
                                        board_temperature = None
                                        if os.path.isfile('/usr/bin/vcgencmd'):
                                            voltage_output = subprocess.check_output(['/usr/bin/vcgencmd', 'get_throttled'])
                                            board_temperature = subprocess.check_output(['/usr/bin/vcgencmd', 'measure_temp'])
                                            board_temperature = board_temperature.decode('utf-8').split("=")[1]
                                            board_temperature = board_temperature.rstrip("\n")
                                        else:
                                            voltage_output = subprocess.check_output(['/opt/vc/bin/vcgencmd', 'get_throttled'])
                                    
                                        power_supply_voltage = None
                                        power_supply_voltage_check = str(run_command('vcgencmd pmic_read_adc EXT5V_V'))
                                        if '=' in power_supply_voltage_check:
                                            power_supply_voltage = power_supply_voltage_check.split('=')[1]
                                            power_supply_voltage = power_supply_voltage.rstrip("\n")
                                            if power_supply_voltage.endswith('V'):
                                                power_supply_voltage = power_supply_voltage[:-1]


                                        voltage_output = voltage_output.decode('utf-8').split("=")[1]
                                        voltage_output = voltage_output.rstrip("\n")

                                        
                                        throttle_messages = {
                                                0: "Under-voltage! Power supply is not strong enough!",
                                                1: "ARM frequency capped!",
                                                2: "Currently operating at reduced speed!",
                                                3: "The controller is operating at reducing speed because it's too warm",
                                                16: 'Under-voltage has occurred. Power supply is not strong enough!',
                                                17: 'Throttling (speed reduction) has occurred.',
                                                18: 'ARM frequency cap has occurred.',
                                                19: 'The controller is OK now, but has gotten very warm earlier.'
                                            }

                                        throttled_binary = bin(int(voltage_output, 0))
                                        warnings = 0
                                        for position, message in throttle_messages.items():
                                            # Check for the binary digits to be "on" for each warning message
                                            if len(throttled_binary) > position and throttled_binary[0 - position - 1] == '1':
                                                if self.DEBUG:
                                                    print("get_throttled:  message; ", message)
                                                if system_warnings:
                                                    system_warnings += ' '  
                                                system_warnings += message
                                                warnings += 1

                                        if self.DEBUG:
                                            if warnings == 0:
                                                print("get_throttled: OK")
                                            else:
                                                print("get_throttled: WARNINGS: ", warnings, ": ", system_warnings)

                                        self.system_warnings = system_warnings

                                        self.get_throttled = voltage_output
                                        if voltage_output and voltage_output != '0x0':
                                        
                                            if self.DEBUG:
                                                print("\nWARNING, SYSTEM IS THROTTLING. POSSIBLE LOW VOLTAGE OR OVERHEATING ISSUE DETECTED!")
                                            
                                            if (int(voltage_output,0) & 0x01) == 0x01:
                                                if self.DEBUG:
                                                    print("- CURRENTLY LOW VOLTAGE")
                                                self.low_voltage = True
                                            elif (int(voltage_output,0) & 0x50000) == 0x50000:
                                                if self.DEBUG:
                                                    print("- PREVIOUSLY LOW VOLTAGE")
                                                self.low_voltage = True
                                            else:
                                                if self.DEBUG:
                                                    print("the throttling issue was not low voltage.. OVERHEATING? ", self.get_throttled)

                                    except Exception as ex:
                                        if self.DEBUG:
                                            print("caught error checking low voltage: " + str(ex))
                                
                                
                                    
                                
                                
                                    try:
                                        self.attached_devices = []
                                        lsusb_output = run_command("lsusb | cut -d' ' -f 7,8,9,10,11,12,13,14,15") # get all words beyond the 7th..
                                        if self.DEBUG:
                                            print("debug: lsusb output: " + str(lsusb_output))
                                    
                                        if lsusb_output != None:
                                            self.attached_devices = str(lsusb_output).splitlines()
                                    
                                        extra_usb_power = False
                                        extra_usb_power_check = str(run_command("cat " + str(self.boot_path) + "/config.txt | grep 'max_usb_current'"))
                                        if 'max_usb_current=1' in extra_usb_power_check:
                                             extra_usb_power = True
                                            
                                    
                                        self.attached_cameras = []
                                        camera_binary = 'libcamera-still'
                                        if os.path.exists('/usr/bin/rpicam-still'):
                                            camera_binary = 'rpicam-still'
                                        libcamera_output = run_command(camera_binary + ' --list-cameras')
                                        if 'No cameras available' in libcamera_output or 'error while loading' in libcamera_output or 'command not found' in libcamera_output:
                                            if self.DEBUG:
                                                print("debug: no libcameras detected.  libcamera_output: " + str(libcamera_output))
                                        else:
                                            if self.DEBUG:
                                                print("libcamera(s) detected: " + str(libcamera_output))
                                            self.attached_cameras = ['camera']
                                        
                                    except Exception as ex:
                                        if self.DEBUG:
                                            print("caught error while checking for attached (USB) devices: " + str(ex))
                                
                                    self.check_ethernet_connected()
                                
                                
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':True, 
                                                      'total_memory':self.total_memory, 
                                                      'available_memory':available_memory, 
                                                      'free_memory':free_memory, 
                                                      'disk_usage':self.disk_usage,
                                                      'disk_errors':self.disk_errors,
                                                      'sd_card_written_kbytes':self.sd_card_written_kbytes,
                                                      #'get_throttled':self.get_throttled,
                                                      'system_warnings':self.system_warnings,
                                                      'low_voltage':self.low_voltage,
                                                      'power_supply_voltage':power_supply_voltage,
                                                      'board_temperature':board_temperature,
                                                      'attached_devices':self.attached_devices,
                                                      'extra_usb_power':extra_usb_power,
                                                      'ethernet_connected':self.ethernet_connected,
                                                      'has_cups':self.has_cups,
                                                      'printing_allowed':self.printing_allowed,
                                                      'connected_printers':self.connected_printers,
                                                      'attached_cameras':self.attached_cameras,
                                                      'user_partition_expanded': self.user_partition_expanded,
                                                      'user_partition_expansion_failed': self.user_partition_expansion_failed,
                                                      'safe_mode_is_active':self.safe_mode_is_active
                                            })
                                )
                                
                            
                            
                            elif action == 'clock_page_init':
                                
                                if self.DEBUG:
                                    print("clock page init requested")
                                
                                shell_date = ""
                                try:
                                    shell_date = run_command("date")
                                except Exception as ex:
                                    print("Error getting shell date: " + str(ex))
                                
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':'ok', 'shell_date':shell_date}),
                                )
                            
                            
                            
                            
                            # /sync_time
                            elif action == 'sync_time':
                                
                                if self.DEBUG:
                                    print("sync_time requested")
                                
                                if os.path.isdir(self.boot_path):
                                
                                    # Place the factory reset file in the correct location so that it will be activated at boot.
                                    #os.system('sudo cp ' + str(self.manual_update_script_path) + ' ' + str(self.actions_file_path))
                                    os.system('sudo rm ' + str(self.hardware_clock_file_path))
                                    os.system('sudo systemctl start systemd-timesyncd.service && sudo hwclock -w')
                                    
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':'ok'}),
                                )
                                
                                
                            
                            
                            elif action == 'boot_into_safe_mode':
                                state = False
                                if self.DEBUG:
                                    print("boot into safe mode requested")
                                if self.exhibit_mode == False:
                                    self.force_reboot_time = int(time.time()) + 10
                                    os.system('sudo touch ' + str(self.safe_mode_path))
                                    if(os.path.isfile(str(self.safe_mode_path))):
                                        state = True
                                
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state}),
                                )
                                
                                
                            elif action == 'extra_usb_power':
                                state = False
                                if self.DEBUG:
                                    print("got call to extra_usb_power")
                                
                                if 'state' in request.body and isinstance(request.body['state'],bool):
                                    if not 'config_txt_lines' in self.persistent_data:
                                        self.persistent_data['config_txt_lines'] = {}
                                    if bool(request.body['state']) == True:
                                        if self.DEBUG:
                                            print("enabling extra USB power")
                                        self.persistent_data['config_txt_lines']['extra_usb_power'] = ['max_usb_current=1']
                                        self.persistent_changed = True
                                    elif 'extra_usb_power' in self.persistent_data['config_txt_lines']:
                                        if self.DEBUG:
                                            print("disabling extra USB power")
                                        del self.persistent_data['config_txt_lines']['extra_usb_power']
                                        self.persistent_changed = True
                                    else:
                                        if self.DEBUG:
                                            print("extra_usb_power was already disabled")
                                    
                                    state = self.update_config_txt()
                                
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state}),
                                )
                                
                                
                            elif action == 'get_certificate':
                                state = False
                                if self.DEBUG:
                                    print("got call to get_certificate")
                                    
                                certificate = None
                                if os.path.isfile(self.ssl_certificate_file_path):
                                    certificate = str(run_command('cat ' + str(self.ssl_certificate_file_path))).strip().rstrip()
                                    if '-----END CERTIFICATE-----' in certificate:
                                        state = True
                                    else:
                                        if self.DEBUG:
                                            print("Error: get_certificate: missing -----END CERTIFICATE----- in certificate")
                                        certificate = None
                                
                                else:
                                    if self.DEBUG:
                                        print("Error: get_certificate: missing certificate file: ", str(self.ssl_certificate_file_path))
                                    
                                    
                                    
                                
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state, 'certificate':certificate}),
                                )
                                
                                
                            elif action == 'get_addon_settings':
                                state = False
                                addon_settings = {}
                                if os.path.isfile(str(self.db_file_path)):
                                    raw_addon_settings = run_command("sqlite3 " + str(self.db_file_path) + " 'SELECT * FROM settings;'")
                                    if raw_addon_settings and isinstance(raw_addon_settings,str) and len(raw_addon_settings) > 10:
                                        for line in str(raw_addon_settings).splitlines():
                                            if len(str(line)) and line.startswith('addons.') and not line.startswith('addons.config.') and '|' in line:
                                                try:
                                                    setting_name = str(line.split('|',1)[0])
                                                    loaded_settings = json.loads(line.split('|',1)[1])
                                                    if str(setting_name).startswith('addons.') and not str(setting_name).startswith('addons.config.') and 'enabled' in loaded_settings:
                                                        addon_settings[setting_name] = {"enabled":loaded_settings['enabled']}
                                                except Exception as ex:
                                                    if self.DEBUG:
                                                        print("get_addon_settings: caught error parsing settings line: ", ex, "\nfailed line: ", line)
                                            #else:
                                            #    if self.DEBUG:
                                            #        print("empty line, or no | in it: ", line)
                                        if addon_settings and len(addon_settings.keys()):
                                            state = True
                                
                                if self.DEBUG:
                                    print("get_addon_settings: final addon_settings: ", addon_settings)
                                
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state, 'addon_settings':addon_settings}),
                                )
                                
                            elif action == 'set_addon_settings':
                                state = False
                                if self.DEBUG:
                                    print("in set_addon_settings")
                                if self.exhibit_mode == False and 'addon_id' in request.body and isinstance(request.body['addon_id'],str) and re.match(r'^[A-Za-z0-9_.-]+$', request.body['addon_id']) and 'settings' in request.body and 'enabled' in request.body['settings'] and isinstance(request.body['settings']['enabled'],bool):
                                    if self.DEBUG:
                                        print("set_addon_settings: provided addon_id: ", request.body['addon_id'])
                                    
                                    
                                    #UPDATE settings
                                    #SET value = REPLACE(value, '\\\"enabled\\\":true', '\\\"enabled\\\":false');
                                    
                                    
                                    
                                    raw_addon_setting = str(run_command("sqlite3 " + str(self.db_file_path) + " \"SELECT value FROM settings WHERE key='addons." + str(request.body['addon_id']) + "';\""))
                                    if '"enabled":true' in raw_addon_setting:
                                        
                                        sqlite_save_command = "sqlite3 " + str(self.db_file_path) + " \"UPDATE settings SET value=REPLACE(value, '\\\"enabled\\\":true', '\\\"enabled\\\":false') WHERE key='addons." + str(request.body['addon_id']) + "';\""
                                        
                                        """
                                        raw_addon_setting = raw_addon_setting.replace('"enabled":true','"enabled":false')
                                        raw_addon_setting = raw_addon_setting.replace('\n','')
                                        raw_addon_setting = raw_addon_setting.replace('\r','')
                                        raw_addon_setting = raw_addon_setting.replace('\033', '')
                                        raw_addon_setting = raw_addon_setting.replace('\\','\\\\\\')
                                        raw_addon_setting = raw_addon_setting.replace('/','\\\\/)')
                                        raw_addon_setting = raw_addon_setting.replace('%','\\\\%')
                                        raw_addon_setting = raw_addon_setting.replace('(','\\(')
                                        raw_addon_setting = raw_addon_setting.replace(')','\\)')
                                        raw_addon_setting = raw_addon_setting.replace("'","\\\'")
                                        raw_addon_setting = raw_addon_setting.replace('"','\\"')
                                        if self.DEBUG:
                                            print("")
                                            print("===")
                                            print(str(raw_addon_setting))
                                            print("===")
                                            print("")
                                            
                                        sqlite_save_command = "sqlite3 " + str(self.db_file_path) + " \"UPDATE settings SET value='" + str(raw_addon_setting) + "' WHERE key='addons." + str(request.body['addon_id']) + "';\""
                                        
                                        """
                                        if self.DEBUG:
                                            print("set_addon_settings: sqlite_save_command:", sqlite_save_command)
                                        
                                        update_check = run_command(sqlite_save_command)
                                        if self.DEBUG:
                                            print("update_check result: ", update_check)
                                        if isinstance(update_check,str):
                                            if 'Syntax error' in str(update_check) or '/bin/sh:' in str(update_check):
                                                if self.DEBUG:
                                                    print("database update seems to have failed: ", update_check)
                                                state = False
                                                #self.send_pairing_prompt("Error saving to database")
                                            else:
                                                state = True
                                        
                                    #addon_settings = run_command("sqlite3 " + str(self.db_file_path) + " 'SELECT * FROM settings;'")
                                    #if isinstance(addon_settings,str):
                                        
                                    
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state}),
                                )
                            
                            # Delete the data directory of an addon (from the addon backups list on the backup page)
                            elif action == 'delete_addon_data':
                                state = False
                                message = ''
                                if self.exhibit_mode == False and 'addon_id' in request.body and isinstance(request.body['addon_id'],str) and re.match(r'^[A-Za-z0-9_.-]+$', request.body['addon_id']) and request.body['addon_id'] not in ('.','..',self.addon_id):
                                    addon_data_dir = os.path.join(str(self.user_profile['dataDir']), request.body['addon_id'])
                                    try:
                                        if os.path.isdir(addon_data_dir):
                                            shutil.rmtree(addon_data_dir)
                                            if self.DEBUG:
                                                print("delete_addon_data: deleted: ", addon_data_dir)
                                        state = True
                                    except Exception as ex:
                                        message = 'Could not delete addon data'
                                        print("delete_addon_data: caught error: ", ex)
                                else:
                                    message = 'Invalid addon id'
                                
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state, 'message':message}),
                                )
                            
                            
                            # Replace an addon with the backup copy that was made of it earlier
                            elif action == 'restore_addon_backup':
                                state = False
                                message = ''
                                if self.exhibit_mode == False and 'addon_id' in request.body and isinstance(request.body['addon_id'],str) and re.match(r'^[A-Za-z0-9_.-]+$', request.body['addon_id']) and request.body['addon_id'] not in ('.','..',self.addon_id):
                                    backup_source_dir = os.path.join(str(self.addon_backups_dir), request.body['addon_id'])
                                    restore_target_dir = os.path.join(str(self.user_profile['addonsDir']), request.body['addon_id'])
                                    if os.path.isdir(backup_source_dir):
                                        try:
                                            if os.path.isdir(restore_target_dir):
                                                shutil.rmtree(restore_target_dir)
                                            shutil.copytree(backup_source_dir, restore_target_dir, symlinks=True)
                                            state = True
                                            if self.DEBUG:
                                                print("restore_addon_backup: restored: ", backup_source_dir, " -> ", restore_target_dir)
                                        except Exception as ex:
                                            message = 'Could not restore addon backup'
                                            print("restore_addon_backup: caught error: ", ex)
                                    else:
                                        message = 'No backup found for this addon'
                                else:
                                    message = 'Invalid addon id'
                                
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state, 'message':message}),
                                )
                            
                            
                            # Make the next boot read-write, so that a system update can be done
                            elif action == 'disable_overlay':
                                state = False
                                if self.exhibit_mode == False and os.path.isdir(self.boot_path):
                                    os.system('sudo touch ' + str(self.boot_path) + '/candle_rw_once.txt')
                                    if self.old_overlay_active:
                                        if self.DEBUG:
                                            print("disable_overlay: disabling old raspi-config overlay system")
                                        os.system('sudo raspi-config nonint disable_bootro')
                                        os.system('sudo raspi-config nonint disable_overlayfs')
                                    state = os.path.isfile(str(self.boot_path) + '/candle_rw_once.txt')
                                
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state}),
                                )
                            
                            
                            # Start updating the recovery partition (in the background)
                            elif action == 'update_recovery_partition':
                                state = False
                                if self.exhibit_mode == False and self.allow_update_via_recovery and (self.busy_updating_recovery == 0 or self.busy_updating_recovery == 5):
                                    threading.Thread(target=self.update_recovery_partition, daemon=True).start()
                                    state = True
                                
                                return APIResponse(
                                  status=200,
                                  content_type='application/json',
                                  content=json.dumps({'state':state}),
                                )
                            
                            else:
                                return APIResponse(
                                  status=404
                                )
                                
                        else:
                            return APIResponse(
                              status=400
                            )
                        
                        
                    
                    
                    
                    elif request.path == '/set-time':
                        try:
                            self.set_time(str(request.body['hours']),request.body['minutes'])
                            
                            now = datetime.datetime.now()
                            
                            return APIResponse(
                              status=200,
                              content_type='application/json',
                              content=json.dumps({'state':True, 'hours':now.hour,'minutes':now.minute}),
                            )
                        except Exception as ex:
                            if self.DEBUG:
                                print("Error setting time: " + str(ex))
                            return APIResponse(
                              status=500,
                              content_type='application/json',
                              content=json.dumps({"state":False}),
                            )

                        
                        
                    elif request.path == '/set-ntp':
                        if self.DEBUG:
                            print("New NTP state = " + str(request.body['ntp']))
                        self.set_ntp_state(request.body['ntp'])
                        return APIResponse(
                          status=200,
                          content_type='application/json',
                          content=json.dumps("Changed Network Time state to " + str(request.body['ntp'])),
                        )
                
                    elif request.path == '/shutdown':
                        self.shutdown()
                        return APIResponse(
                          status=200,
                          content_type='application/json',
                          content=json.dumps("Shutting down"),
                        )
                
                    elif request.path == '/reboot':
                        self.reboot()
                        return APIResponse(
                          status=200,
                          content_type='application/json',
                          content=json.dumps("Rebooting"),
                        )
                        
                    elif request.path == '/restart':
                        self.restart()
                        return APIResponse(
                          status=200,
                          content_type='application/json',
                          content=json.dumps("Restarting"),
                        )
                        
                    elif request.path == '/close_browser':
                        self.last_kiosk_ping_time = 0
                        os.system("pkill -f chrom")
                        self.last_kiosk_ping_time = 0
                        return APIResponse(
                          status=200,
                          content_type='application/json',
                          content=json.dumps("Closing browser"),
                        )
                        
                    elif request.path == '/restart_kiosk':
                        os.system("sudo systemctl restart candle_kiosk.service")
                        return APIResponse(
                          status=200,
                          content_type='application/json',
                          content=json.dumps("Restarting browser"),
                        )
                        
                        
                        
                        
                    # Restore backup
                    elif request.path == '/save':
                        if self.DEBUG:
                            print("SAVING uploaded file")
                        
                        data = []
                        missing_addons_to_install = []
                        already_installed_addons = []
                        photos_in_backup_count = -1 # to skip the first instance of ./data/photo-frame/photos/, which is just the directory without a filename after it
                        state = False
                        filename = ""
                        filedata = ""

                        try:
                            # Save uploaded file
                            filename = request.body['filename']
                            if self.DEBUG:
                                print("upload provided filename: " + str(filename))
                            if filename.endswith('.tar'):
                                
                                if os.path.isfile(self.restore_file_path):
                                    os.system('rm ' + str(self.restore_file_path))
                                    if self.DEBUG:
                                        print("removed old restore file")
                                
                                filedata = str(request.body['filedata'])
                                #base64_data = re.sub('^data:file/.+;base64,', '', filedata)
                                #base64_data = base64_data.replace('^data:file/.+;base64,', '', filedata)
                                if ',' in filedata:
                                    filedata = filedata.split(',')[1]
                                #sub
                                if self.DEBUG:
                                    print("saving to file: " + str(self.restore_file_path))
                                with open(self.restore_file_path, "wb") as fh:
                                    fh.write(base64.b64decode(filedata))
                                    
                                    if os.path.isfile(self.restore_file_path):
                                        if self.DEBUG:
                                            print("file save complete")
                                            
                                        # make sure the tar file is valid
                                        tar_test_command = 'tar -xf ' + str(self.restore_file_path) + ' -O > /dev/null'
                                        if self.DEBUG:
                                            print("tar_test_command: " + str(tar_test_command))
                                            
                                        tar_test = run_command(tar_test_command)
                                        if "error" in tar_test.lower():
                                            state = False
                                            if self.DEBUG:
                                                print("untar test of backup file resulted in error: " + str(tar_test))
                                        else:
                                            
                                            tar_contents_list = run_command('tar -tvf ' + str(self.restore_file_path))
                                            if self.DEBUG:
                                                print("backup restore: tar_contents_list: ", tar_contents_list)
                                            backup_lines = str(tar_contents_list).splitlines()
                                            for backup_line in backup_lines:
                                                if ' ./data/' in backup_line:
                                                    potential_addon_name = backup_line.split(' ./data/')[1]
                                                    if '/' in potential_addon_name and not potential_addon_name.startswith('/'):
                                                        potential_addon_name = potential_addon_name.split('/')[0]
                                                        if os.path.isdir(os.path.join(self.user_profile['addonsDir'], potential_addon_name)):
                                                            if potential_addon_name not in already_installed_addons:
                                                                already_installed_addons.append(potential_addon_name)
                                                                if self.DEBUG:
                                                                    print("backup restore: this addon is already installed: ", potential_addon_name)
                                                        elif potential_addon_name not in missing_addons_to_install:
                                                            missing_addons_to_install.append(potential_addon_name)
                                                            if self.DEBUG:
                                                                    print("backup restore: this addon is not yet installed: ", potential_addon_name)
                                                elif ' ./data/photo-frame/photos/' in backup_line:
                                                    photos_in_backup_count += 1
                                            os.system('cp ' + str(self.restore_backup_script_path) + ' ' + str(self.home_path) + '/.webthings/run_once.sh')
                                            os.system('sudo systemctl start candle_run_script.service &')
                                            
                                            state = True
                                        
                                    else:
                                        if self.DEBUG:
                                            print("Error: self.restore_backup_script_path did not exist?")
                                        state = False
                            else:
                                if self.DEBUG:
                                    print("Error: wrong file extension")
                                state = False
                        
                            
                                
                            #data = self.save_photo(str(request.body['filename']), str(request.body['filedata']), str(request.body['parts_total']), str(request.body['parts_current']) ) #new_value,date,property_id
                            #if isinstance(data, str):
                            #    state = False
                            #else:
                            #    state = True
                            if self.DEBUG:
                                print("save return state: " + str(state))
                            
                            return APIResponse(
                              status=200,
                              content_type='application/json',
                              content=json.dumps({
                                        'state': state, 
                                        'data' : data, 
                                        'missing_addons_to_install': missing_addons_to_install,
                                        'already_installed_addons': already_installed_addons,
                                        'photos_in_backup_count': photos_in_backup_count
                                        }),
                            )
                        except Exception as ex:
                            print("Error saving uploaded file: " + str(ex))
                            return APIResponse(
                              status=500,
                              content_type='application/json',
                              content=json.dumps({'state': False, 'error': "caught error while saving uploaded file: " + str(ex)}),
                            )
                        
                    else:
                        return APIResponse(
                          status=500,
                          content_type='application/json',
                          content=json.dumps("API error"),
                        )
                        
                except Exception as ex:
                    if self.DEBUG:
                        print("Power settings server error: " + str(ex))
                    return APIResponse(
                      status=500,
                      content_type='application/json',
                      content=json.dumps("Error"),
                    )
                    
            else:
                return APIResponse(status=404)
                
        except Exception as e:
            if self.DEBUG:
                print("Failed to handle UX extension API request: " + str(e))
            return APIResponse(
              status=500,
              content_type='application/json',
              content=json.dumps("API Error"),
            )
        
        
        
    def set_time(self, hours, minutes, seconds=0):
        if self.DEBUG:
            print("Setting the new time")
        
        if os.path.isdir('/sys'):
            if hours.isdigit() and minutes.isdigit():
            
                the_date = str(datetime.datetime.now().strftime('%Y-%m-%d'))
        
                time_command = "sudo date --set '" + the_date + " "  + str(hours) + ":" + str(minutes) + ":00'"
                if self.DEBUG:
                    print("new set date command: " + str(time_command))
        
                try:
                    os.system(time_command)
                
                    # If hardware clock module exists, set its time too.
                    if self.hardware_clock_detected:
                        if self.DEBUG:
                            print('set_time: also setting hardware clock time')
                        os.system('sudo hwclock -w')
                    
                except Exception as ex:
                    if self.DEBUG:
                        print("caught error setting new time: " + str(ex))
            
            
    def set_ntp_state(self,new_state):
        if self.DEBUG:
            print("debug: setting NTP state to: " + str(new_state))
        if os.path.isdir('/sys'):
            try:
                if new_state:
                    os.system('sudo timedatectl set-ntp true') 
                    if self.DEBUG:
                        print("Network time turned on")
                else:
                    os.system('sudo timedatectl set-ntp false') 
                    if self.DEBUG:
                        print("Network time turned off")
            except Exception as ee:
                if self.DEBUG:
                    print("caught error changing NTP state: " + str(ee))



    def shutdown(self):
        if self.DEBUG:
            print("Power settings: shutting down gateway")
        os.system('sudo shutdown now') 


    def reboot(self):
        if self.DEBUG:
            print("Power settings: rebooting gateway")
        os.system('sudo reboot') 


    def restart(self):
        if self.DEBUG:
            print("Power settings: restarting gateway")
        os.system('sudo systemctl restart webthings-gateway.service') 


    
    
    def get_avahi_lines(self):
        if self.DEBUG:
            print("debug: in get_avahi_lines")
        avahi_lines = []
        avahi_browse_command = ["avahi-browse","-p","-l","-a","-r","-k","-t"] # avahi-browse -p -l -a -r -k -t
        
        try:
            avahi_scan_result = subprocess.check_output(avahi_browse_command) #.decode()) # , universal_newlines=True, stdout=subprocess.PIPE
            avahi_encoding = 'latin1'
            try:
                if chardet is not None:
                    avahi_encoding = chardet.detect(avahi_scan_result)['encoding'] or 'latin1'
                if self.DEBUG:
                    print("debug: detected avahi output encoding: " + str(avahi_encoding))
            except Exception as ex:
                print("error getting avahi output encoding: " + str(ex))
                
            avahi_scan_result = avahi_scan_result.decode(avahi_encoding)
            for line in avahi_scan_result.split('\n'):
                # replace ascii codes in the string. E.g. /032 is a space
                for x in range(127):
                    anomaly = "\\" + str(x).zfill(3)
                    if anomaly in line:
                        line = line.replace(anomaly,chr(x))
                avahi_lines.append(line)
        
        except Exception as ex:
            if self.DEBUG:
                print("debug: : error in get_avahi_lines: " + str(ex))
                
        return avahi_lines
        
    
    
    def detect_printers(self):
        if self.DEBUG:
            print("debug: in detect_printers")

        self.connected_printers = {}

        if os.path.isdir('/sys'):
            if self.printing_allowed:
            
                try:
            
                    lpstat_output = run_command("lpstat -v")
                    if self.DEBUG:
                        print("debug: detect_printers: 'lpstat -v' before: " + str(lpstat_output))
            
                    cups_output = run_command("sudo lpinfo -l --timeout 10 -v | grep 'uri = lpd://' -A 5")
                    avahi_output = run_command("avahi-browse -p -l -a -r -k -t | grep '_printer._tcp' | grep IPv4")
            
                    #print("\n\n--")
                    #print("cups_output: " + str(cups_output))
                    #print("--")
                    #print("cups_parts: " + str(cups_parts))
                    #print("--")
                    #print("avahi_output: " + str(avahi_output))
                    #print("--\n\n")
            
                    if avahi_output != None and cups_output != None:
                        cups_parts = str(cups_output).split('Device: uri = lpd://')
                        if self.DEBUG:
                            print("debug: detected number of printers: " + str(len(cups_parts)-1))
            
                        printer_counter = 0
                        found_default_printer_again = False
            
                        for printer_info in cups_parts:
                            printer_counter += 1
                            if len(str(printer_info)) > 10:
                                if self.DEBUG:
                                    print("\ndebug: printer_info: " + str(printer_info))
                                printer_lines = str(printer_info).splitlines()
                                for printer_line in printer_lines:
                                    if 'make-and-model =' in printer_line:
                                        printer_name = printer_line.split('make-and-model =')[1]
                                
                                        if len(printer_name) > 2:
                                            safe_printer_name = printer_name.strip()
                                            safe_printer_name = safe_printer_name.replace(' ','_')
                                            safe_printer_name = re.sub(r'\W+', '', safe_printer_name)
                                            if self.DEBUG:
                                                print("\ndebug: safe_printer_name: " + str(safe_printer_name))
                                            for line in str(avahi_output).splitlines():
                                                if self.DEBUG:
                                                    print("debug: avahi line: " + str(line))
                                                ip_address_list = re.findall(r'(?:\d{1,3}\.)+(?:\d{1,3})', str(line))
                                                if len(ip_address_list) > 0:
                                                    ip_address = str(ip_address_list[0])
                                                    if valid_ip(ip_address):
                                                    
                                                        self.connected_printers[safe_printer_name] = {'id':safe_printer_name,'ip':ip_address,'default':False}
                                                    
                                                        if self.DEBUG:
                                                            print("debug: avahi-browse line with valid IP: " + str(line))
                                                            print("debug: ADDING PRINTER: " + str(safe_printer_name) + "  ->  " + str(ip_address))
                                                        add_printer_command = "sudo lpadmin -p " + str(safe_printer_name) + " -E -v socket://" + str(ip_address) + "  -o printer-error-policy=abort-job"
                                                        if self.DEBUG:
                                                            print("debug: add_printer_command: " + str(add_printer_command))
                                                        run_command(str(add_printer_command)) # -P # -o printer-error-policy=abort-job -u allow:all
                                                
                                                        if not 'default_printer' in self.persistent_data:
                                                            if self.DEBUG:
                                                                print("debug: Setting initial default printer: " + str(safe_printer_name))
                                                            self.persistent_data['default_printer'] = safe_printer_name
                                                            found_default_printer_again = True
                                                        else:
                                                            if self.persistent_data['default_printer'] == safe_printer_name:
                                                                found_default_printer_again = True
                                            
                                                        if printer_counter == len(cups_parts) and found_default_printer_again == False:
                                                            if self.DEBUG:
                                                                print("could not find the previous default printer again, setting a new one")
                                                            self.persistent_data['default_printer'] = safe_printer_name
        
                        if found_default_printer_again == True and 'default_printer' in self.persistent_data:
                            if self.DEBUG:
                                print("Found the default printer (again): " + str(self.persistent_data['default_printer']))
                            run_command('lpoptions -d  ' + str(self.persistent_data['default_printer']))
                            self.connected_printers[ self.persistent_data['default_printer'] ]['default'] = True
                
            
                except Exception as ex:
                    print("Error in detect_printers: " + str(ex))
        
            lpstat_output = run_command("lpstat -v")
            if self.DEBUG:
                print("debug: lpstat -v after printer scan: " + str(lpstat_output))
                print("\ndebug: self.connected_printers:\n")
                print("self.connected_printers: \n", json.dumps(self.connected_printers, indent=4, sort_keys=True))
        
        
            #if not 'No destinations added' in lpstat_output:
            #    for connected in lpstat_output.splitlines():
            #        if ':' in connnected:
            #            connected = connected.replace('device for ','')
            #            connected = connected.replace('socket://','')
            #            connected_parts = connected.split(':')
                    
            
            
        return self.connected_printers
       
       
    
    def update_backup_info(self, directory=None):
        if self.DEBUG:
            print("debug: in update_backup_info")
        try:
            if directory == None:
                directory = self.user_profile['baseDir']
                
            if os.path.isdir(self.addon_backups_dir):
                self.addon_backups = os.listdir(self.addon_backups_dir)
                
            self.backup_file_exists = os.path.isfile(self.backup_file_path)
            self.restore_file_exists = os.path.isfile(self.restore_file_path)
            self.photo_frame_installed = os.path.isdir(self.photos_dir_path)
            self.disk_usage = shutil.disk_usage(directory) # TODO: it makes no sense to query other directories, as that would create a mismatched self.disk_usage
            self.get_backup_sizes()
            if self.DEBUG:
                print("update_backup_info: self.disk_usage for: ", directory, self.disk_usage)
        except Exception as ex:
            print("error in update_backup_info: " + str(ex))



    # Gets the size of files and folders for the extended backup
    def get_backup_sizes(self):
        if self.DEBUG:
            print("debug: in get_backup_sizes")
            
        # get logs file size
        if os.path.exists(self.log_db_file_path):
            self.log_size = os.path.getsize(self.log_db_file_path)
            if self.DEBUG:
                print("debug: log_size: " + str(self.log_size))
        else:
            if self.DEBUG:
                print("Error, log database file did not exist?")
            
        # calculate photos dir size
        if os.path.isdir(self.photos_dir_path):
            photos_size = 0
            for path, dirs, files in os.walk(self.photos_dir_path):
                for f in files:
                    fp = os.path.join(path, f)
                    photos_size += os.path.getsize(fp)
            if self.DEBUG:
                print("debug: photos_size: " + str(photos_size))
            self.photos_size = photos_size
        else:
            if self.DEBUG:
                print("photos dir did not exist, photo-frame addon not installed?: " + str(self.photos_dir_path))
                
                
        # calculate uploads dir size
        if os.path.isdir(self.uploads_dir_path):
            uploads_size = 0
            for path, dirs, files in os.walk(self.uploads_dir_path):
                for f in files:
                    fp = os.path.join(path, f)
                    uploads_size += os.path.getsize(fp)
            if self.DEBUG:
                print("uploads_size: " + str(uploads_size))
            self.uploads_size = uploads_size
        else:
            if self.DEBUG:
                print("Error, uploads dir did not exist?")


    def backup(self):
        if self.DEBUG:
            print("in backup. self.backup_more: " + str(self.backup_more))
        
        # reset indicators
        self.backup_logs_failed = False
        self.backup_photos_failed = False
            
        try:
            if not os.path.isdir(self.backup_dir):
                if self.DEBUG:
                    print("creating backup directory in data path: " + str(self.backup_dir))
                os.mkdir(self.backup_dir)
                
            if os.path.isfile(self.backup_file_path):
                if self.DEBUG:
                    print("removing old backup file: " + str(self.backup_file_path))
                os.system('rm ' + self.backup_file_path)
                
            if len(self.backup_file_path) > 10:
                extra_tar_commands = ""
                #log_option = ""
                #photos_option = ""
                #uploads_option = ""

                touch_all_data_folder_command = 'echo "$(date)" > "$1"/candle_backuped.txt'
                touch_all_data_folder_command = "find .  -maxdepth 1 -type d -exec sh -c '" + str(touch_all_data_folder_command) + "' _ {}"
                touch_all_data_folder_command = 'cd ' + str(self.user_profile['dataDir']) + '; ' + str(touch_all_data_folder_command)
                touch_all_data_folder_command = touch_all_data_folder_command + " \\"
                touch_all_data_folder_command = touch_all_data_folder_command + ';'
                if self.DEBUG:
                    print("running command to touch al data folders: \n" + str(touch_all_data_folder_command))
                
                run_command(touch_all_data_folder_command)
                os.system('rm ' + str(os.path.join(str(self.user_profile['dataDir']),'candle_backuped.txt')))
                
                # backup the logs metadata to a file in data/power-settings, so that it will also be backuped and can be restored later.
                log_meta = run_command("sqlite3 " + str(self.log_db_file_path) + " 'SELECT id, descr, maxAge FROM metricIds'")
                if str(log_meta).startswith('Error'):
                    if self.DEBUG:
                        print("power settings debug: backup: got error. probably because no logs have been created yet?: " + str(log_meta))
                else:
                    if os.path.exists(str(self.log_meta_file_path)):
                        if self.DEBUG:
                            print("had to delete an old logs meta file first")
                        os.unlink(str(self.log_meta_file_path))
                        if os.path.exists(str(self.log_meta_file_path)):
                            if self.DEBUG:
                                print("Error, failed to delete old logs meta file: " + str(self.log_meta_file_path))
                        
                    with open(str(self.log_meta_file_path) , "w") as log_meta_file:
                        if self.DEBUG:
                            print("writing logs meta data to logs_meta.sqlite3 file: \n" + str(log_meta) + "\n")
                        log_meta_file.write(str(log_meta))
                    if self.DEBUG:
                        if os.path.exists(str(self.log_meta_file_path)):
                            print("log meta file saved successfully")
                        else:
                            print("log meta file failed to save: " + str(self.log_meta_file_path))
                
                if self.backup_more == True:
                    
                    self.get_backup_sizes()
                    
                    # if logs and photos together are less than 90Mb, then all is well.
                    if self.log_size + self.photos_size + self.uploads_size < 90000000:
                        if self.log_size != 0:
                            if self.DEBUG:
                                print("adding logs to the backup command")
                            extra_tar_commands += '; tar -rf ' + str(self.backup_file_path)  + ' ' + os.path.join('.','log','logs.sqlite3')
                        if self.photos_size != 0:
                            if self.DEBUG:
                                print("adding photos to the backup command")
                            extra_tar_commands += '; tar -rf ' + str(self.backup_file_path)  + ' ' + os.path.join('.','data','photo-frame','photos')
                        if self.uploads_size != 0:
                            if self.DEBUG:
                                print("adding uploads to the backup command")
                            extra_tar_commands += '; tar -rf ' + str(self.backup_file_path)  + ' ' + os.path.join('.','uploads')
                        
                        
                    
                    # if together they are too big, then prioritize the photos
                    elif self.photos_size < 90000000 and self.photos_size != 0:
                        self.backup_logs_failed = True
                        extra_tar_commands += '; tar -rf ' + str(self.backup_file_path)  + ' ' + os.path.join('.','addons','photo-frame','photos')
                        if self.DEBUG:
                            print("adding photos to backup command, but logs were too big")
                        
                    # If the photos are too big, perhaps the logs can be backuped in their entirety
                    elif self.log_size < 90000000 and self.log_size != 0:
                        if self.DEBUG:
                            print("adding big log to backup command, at the cost of photos")
                        #log_option = './log '
                        extra_tar_commands += '; tar -rf ' + str(self.backup_file_path)  + ' ' + os.path.join('.','log','logs.sqlite3') #'self.log_db_file_path + ' -T -'
                        self.backup_photos_failed = True
                    
                    
                        
                    # if both were too big, then that's bad.
                    else:
                        self.backup_photos_failed = True
                        self.backup_logs_failed = True
                        if self.DEBUG:
                            print("Warning, both logs and photos are too big for the backup")
                    
                else:
                    if self.DEBUG:
                        print("self.backup_more was false, skipping logs, photos and uploads")
                
                backup_command = 'cd ' + str(self.user_profile['baseDir']) + '; find ./config ./data ./hasdata -maxdepth 2 -name "*.json" -o -name "*.xtt" -o -name "*.yaml" -o -name "*.xml" -o -name "*.sqlite3" -o -name "*.blacklisted_devices" -o -name "*.trusted_devices" -o -name "*.ignored_devices" -o -name "*.db" -o -name "*.txt" -o -name "*.ini" -o -name "*.backup" -o -name "*.data" -o -name "chip*" -o -name "thread" -o -name "data" -o -name "hasdata" | grep -v "/._" | tar -cf ' + str(self.backup_file_path) + ' -T -' 
                backup_command += extra_tar_commands
                
                
                
                if self.DEBUG:
                    print("Running backup command: " + str(backup_command))
                run_command(backup_command)
                
                clean_up_backup_command = r"/.webthings/data -maxdepth 1 -type d -exec sh -c 'rm $1/candle_backuped.txt' _ {} \; 2> /dev/null"
                clean_up_backup_command = "find " + str(self.home_path) + clean_up_backup_command
                run_command(clean_up_backup_command)
                
    

            #soft_link = 'ln -s ' + str(self.backup_download_file_path) + " " + str(self.self.backup_download_dir)
            #if self.DEBUG:
            #    print("linking: " + soft_link)
            #os.system(soft_link)
            if os.path.isdir(self.backup_dir) and not os.path.islink(self.backup_download_dir) and not os.path.isdir(self.backup_download_dir):
                symlink_command = 'ln -s ' + self.backup_dir + ' ' + self.backup_download_dir
                if self.DEBUG:
                    print("creating symlink command: " + str(symlink_command))
                os.system(symlink_command) # backup files can now be downloaded
            else:
                if self.DEBUG:
                    print("\nError, could not create symlink to backup download directory. Perhaps already linked?: " + str(os.path.islink(self.backup_download_dir)))
            
            
            if os.path.exists(str(self.log_meta_file_path)):
                if self.DEBUG:
                    print("Backup should now be created, so deleting logs meta file")
                os.unlink(str(self.log_meta_file_path))
                if os.path.exists(str(self.log_meta_file_path)):
                    if self.DEBUG:
                        print("Error, failed to delete logs meta file: " + str(self.log_meta_file_path))
            
            return True
        except Exception as ex:
            if self.DEBUG:
                print("caught error while creating backup: " + str(ex))
        return False




    def initial_addons_backup(self):
        if self.DEBUG:
            print("debug: in initial_addons_backup")

        if not os.path.isdir(str(self.user_profile['addonsDir'])):
            return
        if not os.path.isdir(self.addon_backups_dir):
            os.makedirs(self.addon_backups_dir, exist_ok=True)
        
        for d in sorted(os.listdir(str(self.user_profile['addonsDir']))):
            if not str(d).startswith('.'):
                if len(str(d)) > 2 and str(d) != 'package':
                    source_dir = os.path.join(str(self.user_profile['addonsDir']),str(d))
                    target_dir = os.path.join(str(self.addon_backups_dir),str(d))
                    
                    if os.path.isdir(source_dir) and not os.path.isdir(target_dir):
                        if os.path.exists('/dev/mmcblk0p4'):
                            free_space = str(run_command('df -h --output=avail /dev/mmcblk0p4 | tail -1')).strip().rstrip()
                            if self.DEBUG:
                                print("initial_addons_backup: free_space: ", free_space)
                            if not free_space.endswith('G'):
                                if self.DEBUG:
                                    print("not enough disk space remaining to create an addon backup")
                                continue
                                
                        if self.DEBUG:
                            print("debug: initial_addons_backup: creating a backup copy of: ", d, " at: ", target_dir)
                        copy_result = run_command('cp -r ' + str(source_dir) + ' ' + str(self.addon_backups_dir) + str(os.sep))
                        if self.DEBUG:
                            print("initial_addons_backup: copy result: ", copy_result)
                        time.sleep(10)



    # check what version of the recovery partition is installed
    def check_recovery_partition(self):
        if self.DEBUG:
            print("debug: in check_recovery_partition")
        
        self.allow_update_via_recovery = False
        self.recovery_partition_exists = False
        return
            
        try:
            lsblk_output = run_command('lsblk')
            if not 'mmcblk0p4' in lsblk_output:
                if self.DEBUG:
                    print("debug: warning, recovery partition is not supported")
                self.recovery_partition_exists = False
            else:
                if self.DEBUG:
                    print("debug: mmcblk0p4 partition exists")
                self.recovery_partition_exists = True
                
                if not os.path.exists(self.recovery_partition_mount_point):
                    os.system('sudo mkdir -p ' + str(self.recovery_partition_mount_point))
                
                candle_version_text_path = os.path.join(self.recovery_partition_mount_point,'candle_version.txt')
                candle_recovery_text_path = os.path.join(self.recovery_partition_mount_point,'candle_recovery.txt')
                if os.path.exists(candle_recovery_text_path) or os.path.exists(candle_version_text_path):
                    if self.DEBUG:
                        print("debug: warning, partition 3 seems to already be mounted")
                else:
                    
                    if os.path.exists(self.recovery_partition_mount_point):
                        if self.DEBUG:
                            print("debug: mounting recovery partition")
                        os.system('sudo mount -r -t auto /dev/mmcblk0p3 ' + self.recovery_partition_mount_point)
                        time.sleep(.2)
                    else:
                        if self.DEBUG:
                            print("Error, mount point for recovery partition did not exist")
                        return
                    
                # Check if the recovery partition was mounted properly
                if os.path.exists(candle_recovery_text_path) == False and os.path.exists(candle_version_text_path) == False:
                    if self.DEBUG:
                        print("ERROR, mounting recovery partition failed") # could be a rare occurrence of an unformatted recovery partition
                        if os.path.exists(os.path.join(self.recovery_partition_mount_point,'bin')):
                            print("However, /bin does exist, so the partition is mounted? Very strange")
                            # TODO: inform user that there's a squatter
                            
                else:
                    if os.path.exists(candle_version_text_path):
                        with open(candle_version_text_path, "r") as version_file:
                            self.alt_candle_version = int(version_file.read())
                            if self.DEBUG:
                                print("debug: alt candle partition version: " + str(self.alt_candle_version))
                    elif os.path.exists(candle_recovery_text_path):
                        with open(candle_recovery_text_path, "r") as version_file:
                            self.recovery_version = int(version_file.read())
                            if self.DEBUG:
                                print("debug: recovery partition version: " + str(self.recovery_version))
                    
                    # not really needed at the moment, as a 32 bit partition is fine for both types of systems for now.
                    if os.path.exists(os.path.join(self.recovery_partition_mount_point,'64bits.txt')) or os.path.exists(os.path.join(self.recovery_partition_mount_point,'candle_64bits.txt')):
                        self.recovery_partition_bits = 64
                    
                    
                    # Check if the kernel modules of the recovery partition are the correct version, since the recovery partition is started with the kernel from the system partition.
                    # But only make the effort if the system isn't connected via Ethernet already.
                    """
                    uname_parts = run_command('uname -a').split()
                    if len(uname_parts) > 2:
                        linux_version_string = str(uname_parts[2])
                        if self.DEBUG:
                            print("linux_version_string: " + str(linux_version_string))
                        intended_kernel_modules_path = '/mnt/recoverypart/lib/modules/' + linux_version_string
                        
                        if os.path.exists('/mnt/recoverypart/lib/modules'):
                            if not os.path.exists(intended_kernel_modules_path):
                                if self.DEBUG:
                                    print("Warning, will attempt to fix incorrect kernel modules folder: " + str(intended_kernel_modules_path))
                                os.system('sudo rm -rf /mnt/recoverypart/lib/modules/*; sudo cp -r /lib/modules/* /mnt/recoverypart/lib/modules/')
                                
                            else:
                                if self.DEBUG:
                                    print("OK, The recovery partition has the correct kernel modules folder")
                        else:
                            if self.DEBUG:
                                print("Error, the /lib/modules folder could not be found; is the recovery partition really mounted?")
                    """
                    
                os.system('sudo umount ' + str(self.recovery_partition_mount_point))
                
                if self.recovery_version == 0:
                    if self.DEBUG:
                        print("debug: unable to get recovery partition version (0)")
                elif self.recovery_version < self.latest_recovery_version:
                    if self.DEBUG:
                        print("debug: recovery partition should be updated")
                elif self.recovery_version >= self.latest_recovery_version:
                    if self.DEBUG:
                        print("debug: recovery partition is up to date")
                    # recovery partition is up to date
                    
                    if os.path.exists(self.boot_path + '/cmdline-update.txt') == False:
                        if os.path.exists(self.boot_path):
                            if self.DEBUG:
                                print("creating missing cmdline-update.txt")
                            os.system('echo "console=tty3 root=/dev/mmcblk0p3 rootfstype=ext4 elevator=deadline fsck.repair=yes rootwait consoleblank=0 net.ifnames=0 quiet plymouth.ignore-serial-consoles splash logo.nologo" | sudo tee ' + str(self.boot_path) + '/cmdline-update.txt')
                    
                    if os.path.exists(self.boot_path + '/cmdline-update.txt'):
                        if self.DEBUG:
                            print("cmdline-update.txt exists, update may happen via recovery partition")
                        
                        if self.DEBUG:
                            print("Update may happen via recovery partition (if the network cable is also plugged in)")
                        self.allow_update_via_recovery = True
                        
                        #if self.bits == 64:
                            
                
        except Exception as ex:
            if self.DEBUG:
                print("Error in check_recovery_partition: " + str(ex))
            


    
    

    def update_recovery_partition(self):
        if self.DEBUG:
            print("in update_recovery_partition (blocked)")
        return
        if os.path.isdir(self.boot_path):
            try:
            
                if self.is_mac:
                    print("not updating recovery partition on a Mac")
                    return
                # this should never be needed... but just in case.
                lsblk_output = run_command('lsblk')
                if not 'mmcblk0p4' in lsblk_output:
                    if self.DEBUG:
                        print("Error, updating recovery partition was called, but system does not have four partitions. Aborting!")
                    return
            
                if self.busy_updating_recovery > 0:
                    if self.DEBUG:
                        print("Warning, already busy update_recovery_partition. Aborting.")
                    return
                
                self.updating_recovery_failed = False
                self.busy_updating_recovery = 1
            
                recovery_partition_file_path = os.path.join(self.user_profile['baseDir'],'recovery.fs.tar.gz')
                if os.path.exists(str(recovery_partition_file_path)):
                    if self.DEBUG:
                        print("Warning, recovery.fs.tar.gz already exists. Deleting")
                    os.system('sudo rm ' + str(recovery_partition_file_path))
                
                recovery_fs_file_path = os.path.join(self.user_profile['baseDir'],'recovery.fs')
                if os.path.exists(str(recovery_fs_file_path)):
                    if self.DEBUG:
                        print("Warning, recovery.fs.tar.gz already exists. Deleting")
                    os.system('sudo rm ' + str(recovery_fs_file_path))
                
            
                recovery_checksum = None
                try:
                    with urllib.request.urlopen('http://www.candlesmarthome.com/img/recovery/recovery.fs.tar.gz.checksum') as f:
                        recovery_checksum = f.read().decode('utf-8')
                        recovery_checksum = recovery_checksum.strip()
                        if self.DEBUG:
                            print("recovery checksum should be: ->" + str(recovery_checksum) + "<-")
                except Exception as ex:
                    if self.DEBUG:
                        print("Aborting recovery partition update, error trying to download image checksum: " + str(ex))
                    self.updating_recovery_failed = True
                    return
            
                if recovery_checksum == None:
                    if self.DEBUG:
                        print("Aborting recovery partition update, desired recovery checksum was still None")
                    self.updating_recovery_failed = True
                    return
            
            
                if os.path.exists(os.path.join(self.recovery_partition_mount_point,'bin')):
                    if self.DEBUG:
                        print("Warning, recovery partition seemed to already be mounted! Will attempts to unmount it first")
                    os.system('sudo umount ' + str(self.recovery_partition_mount_point))
                    if os.path.exists(os.path.join(self.recovery_partition_mount_point,'bin')):
                        if self.DEBUG:
                            print("Error, unmounting recovery partition (that shouldn't have been mounted in the first place) failed")
                        self.updating_recovery_failed = True
                        return
            
                os.system('wget https://www.candlesmarthome.com/img/recovery/recovery.fs.tar.gz -O ' + str(recovery_partition_file_path))
            
                if not os.path.exists(str(recovery_partition_file_path)):
                    if self.DEBUG:
                        print("recovery image failed to download, waiting a few seconds and then trying once more")
                    time.sleep(10)
                    os.system('wget https://www.candlesmarthome.com/img/recovery/recovery.fs.tar.gz -O ' + str(recovery_partition_file_path))
                    #os.system('cd /home/pi/.webthings; rm recovery.fs; wget https://www.candlesmarthome.com/img/recovery/recovery.fs.tar.gz -O recovery.fs.tar.gz') #; tar -xf recovery.fs.tar.gz
            
                if not os.path.exists(str(recovery_partition_file_path)):
                    if self.DEBUG:
                        print("Recovery partition file failed to download")
                    self.updating_recovery_failed = True
                    return
            
                if self.DEBUG:
                    print("recovery partition file downloaded OK")
            
                downloaded_recovery_file_checksum = run_command("md5sum " + str(recovery_partition_file_path) + " | awk '{print $1}'")
                downloaded_recovery_file_checksum = downloaded_recovery_file_checksum.strip()
                if self.DEBUG:
                    print("file checksum    : ->" + str(downloaded_recovery_file_checksum) + "<-")
                    print("desired checksum : ->" + str(recovery_checksum) + "<-")
                    print("downloaded_recovery_file_checksum length should be 32: " + str(len(downloaded_recovery_file_checksum)))
                    print("recovery_checksum length should be 32: " + str(len(recovery_checksum)))
                if len(recovery_checksum) == 32 and len(downloaded_recovery_file_checksum) == 32 and str(recovery_checksum) == str(downloaded_recovery_file_checksum):
                    if self.DEBUG:
                        print("checksums matched")
                    self.busy_updating_recovery = 2
                
                else:
                    if self.DEBUG:
                        print("Aborting, downloaded recovery img file checksums did not match")
                    self.updating_recovery_failed = True
                    os.system('sudo rm ' + str(recovery_partition_file_path))
                    return
            
                self.busy_updating_recovery = 2
            
                os.system('cd ' + str(self.user_profile['baseDir']) + '; tar -xf recovery.fs.tar.gz')
            
            
                # Recovery image failed to download/extract
                if os.path.exists(str(recovery_fs_file_path)) == False:
                    if self.DEBUG:
                        print("recovery image failed to download or extract!")
                    os.system('sudo rm ' + str(recovery_fs_file_path) + '; sudo rm ' + str(recovery_partition_file_path))
                    self.updating_recovery_failed = True
                
                # Good to go!
                else:
                    if self.DEBUG:
                        print("recovery image file was downloaded and extracted successfully")
                    self.busy_updating_recovery = 3
                
                    #os.system('sudo mkfs -g -t ext4 /dev/mmcblk0p3 -F') # format the partition first
                    os.system('sudo dd if=/dev/zero of=/dev/mmcblk0p3 bs=1M') # empty
                
                    self.busy_updating_recovery = 4
                
                    os.system('sudo dd if=' + str(recovery_fs_file_path) + ' of=/dev/mmcblk0p3 bs=1M; sudo rm ' + str(recovery_fs_file_path) + '; sudo rm ' + str(recovery_partition_file_path))

                    self.check_recovery_partition()
                
                    if self.recovery_version >= self.latest_recovery_version:
                        self.busy_updating_recovery = 5
                
                # clean up any downloaded files
                if os.path.exists(str(recovery_partition_file_path)):
                    if self.DEBUG:
                        print("Warning, recovery.fs.tar.gz already exists. Deleting")
                    os.system('sudo rm ' + str(recovery_partition_file_path))
                
                if os.path.exists(str(recovery_fs_file_path)):
                    if self.DEBUG:
                        print("Warning, recovery.fs.tar.gz already exists. Deleting")
                    os.system('sudo rm ' + str(recovery_fs_file_path))
                    
                
            except Exception as ex:
                print("Error in update_recovery_partition: " + str(ex))
        
            # old method of mounting the entire disk image
            #sudo losetup --partscan /dev/loop0 recovery.fs
            #sudo dd if=/dev/loop0p2 of=/dev/mmcblk0p3 bs=1M
            #losetup --detach /dev/loop0
        
    


    def switch_to_recovery(self):
        if self.DEBUG:
            print("in switch_to_recovery (blocked)")
        return False

        try:
            if self.recovery_version > 0 and self.recovery_version == self.latest_recovery_version:
                if os.path.exists(self.boot_path + '/cmdline-update.txt') and os.path.exists(self.boot_path + '/cmdline-candle.txt'):
                    if self.busy_updating_recovery == 0 or self.busy_updating_recovery == 5:
                        self.check_ethernet_connected()
                        if self.ethernet_connected:
                            if self.DEBUG:
                                print("copying recovery cmdline over the existing one")
                            os.system('sudo cp ' + str(self.boot_path) + '/cmdline-update.txt ' + str(self.boot_path) + '/cmdline.txt')
                            return True
                        
                        else:
                            if self.DEBUG:
                                print("Error, no ethernet cable connected")    
                    else:
                        if self.DEBUG:
                            print("Error, will not start switch to recovery as busy_updating_recovery is in limbo, indicating a failed recovery partition update: " + str(self.busy_updating_recovery))
                else:
                    if self.DEBUG:
                        print("Error, cmdline-update.txt or cmdline-candle.txt does not exist")
            else:
                if self.DEBUG:
                    print("Error, recovery partition does not exist/has not been installed (still version 0)")
                    
        except Exception as ex:
            if self.DEBUG:
                print("Error in switch_to_recovery: " + str(ex))
        return False
        
        
        
    def expand_user_partition(self):
        if self.DEBUG:
            print("in expand_user_partition")
            
            
        if self.is_mac:
            print("not expanding user partition on a Mac")
            return
        # List unused disk space: 
        # echo -e "F\nq" | sudo fdisk /dev/mmcblk0
        
        # current partition size in gigabytes:
        # fdisk -l | grep mmcblk0p4 | awk '{print $5}' | tr -d 'G\n'
        
        # starting sector:
        # sudo fdisk -l | grep mmcblk0p4 | awk '{print $2}' | tr -d 'G\n'
        
        #if not os.path.exists(self.boot_path + '/candle_user_partition_expanded.txt'):
        if self.user_partition_expanded == False:
            
            if os.path.isdir(self.boot_path):
            
                # save information to candle_log.txt
                date_string = run_command('date')
                if self.DEBUG:
                    print("date: " + str(date_string))    
                os.system('echo "' + str(date_string) + ' expanding user partition" | sudo tee -a ' + str(self.boot_path) + '/candle_log.txt')
                os.system('sudo fdisk -l | sudo tee -a ' + str(self.boot_path) + '/candle_log.txt')
                if os.path.exists(self.home_path + '/.webthings/candle.log'):
                    os.system('echo "' + str(date_string) + ' expanding user partition" | sudo tee -a ' + str(self.home_path) + '/.webthings/candle.log')
            
                start_sector = run_command("sudo fdisk -l | grep mmcblk0p4 | awk '{print $2}' | tr -d '\n'")
                if isinstance(start_sector, str) and start_sector.isdigit() and len(start_sector) > 4:
                    if self.DEBUG:
                        print("start sector: " + str(start_sector))
            
                    #expand_command = 'echo -e "d\n4\nn\np\n' + str(start_sector) + '\n\nN\np\nq" | sudo fdisk /dev/mmcblk0'
                    expand_command = 'printf "d\\n4\\nn\\np\\n' + str(start_sector) + '\\n\\nN\\nw\\nq\\n" | sudo fdisk /dev/mmcblk0'
                    #expand_string = "d\n4\nn\np\n" + str(start_sector) + "\n\nN\nw\nq"
                    if self.DEBUG:
                        print("expand_command: " + str(expand_command))
                    expand_output = run_command(expand_command)
                    if self.DEBUG:
                        print("expand output: " + str(expand_output))
                    resize2fs_output = run_command('sudo resize2fs /dev/mmcblk0p4')
                    if self.DEBUG:
                        print("resize2fs_output: " + str(resize2fs_output))
                        print("rebooting...")
                    
                
                    new_unused_space = int(run_command("sudo parted /dev/mmcblk0 unit B print free | grep 'Free Space' | tail -n1 | awk '{print $3}' | tr -d 'B\n'"))
                    #print("unused_volume_space: " + str(self.unused_volume_space))
            
                    if new_unused_space < 1000000000:
                        self.user_partition_expanded = True
                        os.system('sudo touch ' + str(self.boot_path) + '/candle_user_partition_expanded.txt')
                        os.system('sudo reboot')
                    else:
                        self.user_partition_expansion_failed = True
                
                    return True
                
                else:
                    if self.DEBUG:
                        print("start_sector was not a (long) digit")
        else:
            if self.DEBUG:
                print("spotted file indicating file_system was already expanded?")

        return False
        
        

        
        
        
    def reinstall_app_store(self):
        if self.DEBUG:
            print("In reinstall_app_store")
        safe_mode_appstore_dir_path = os.path.join(self.safe_mode_addons_dir,'candleappstore')
        if os.path.isdir(str(safe_mode_appstore_dir_path)):
            if os.path.isdir(self.candleappstore_path):
                os.system('rm -rf ' + str(self.candleappstore_path))
            os.system('cp -r ' + str(safe_mode_appstore_dir_path) + ' ' + str(self.candleappstore_path))
            if os.path.isdir(self.candleappstore_path):
                run_command('sleep 1; sudo systemctl restart webthings-gateway.service')
                return True
        return False
    
    
    def install_cutting_edge_app_store(self):
        try:
            git_command = "git clone https://github.com/createcandle/candleappstore.git /tmp/candleappstore"
            target_dir = os.path.join(self.user_profile['addonsDir'], 'candleappstore')
            if self.DEBUG:
                print(" - target_dir:" + str(target_dir))
                print(" - git command: \n" + str(git_command))
            
            if os.path.exists('/usr/sbin/resolvconf'):
                if self.DEBUG:
                    print("- calling resolvconf -u first for good measure")
                os.system('sudo /usr/sbin/resolvconf -u')
            
            if 'addons' in target_dir and 'candleappstore' in target_dir:
                if os.path.isdir('/tmp/candleappstore'):
                    os.system("rm -rf /tmp/candleappstore")
                    if self.DEBUG:
                        print(" - warning, had to clean up existing temporary dir /tmp/candleappstore")
            
                os.system('mkdir -p /tmp/candleappstore')
                os.system('rm -rf /tmp/candleappstore/*')
                
                if os.path.isdir('/tmp/candleappstore'):
                    if self.DEBUG:
                        print(" - GIT cloning candleappstore into /tmp/candleappstore")
                    git_check = run_command(git_command)
                    if self.DEBUG:
                        print("git_check: ", git_check)
                    if os.path.isdir('/tmp/candleappstore/pkg') and os.path.isdir('/tmp/candleappstore/js') and os.path.isdir('/tmp/candleappstore/views') and os.path.isfile('/tmp/candleappstore/package.sh'):
                        os.system('chmod +x /tmp/candleappstore/package.sh')
                        create_appstore_package = run_command('cd /tmp/candleappstore;./package.sh')
                        if self.DEBUG:
                            print("create_appstore_package check: ", create_appstore_package)
                        if isinstance(create_appstore_package,str) and os.path.isdir('/tmp/candleappstore/lib'):
                            if os.path.isdir(target_dir):
                                os.system('rm -rf ' + str(target_dir))
                            if os.path.isdir(target_dir) == False:
                                os.system("mv /tmp/candleappstore " + str(target_dir))
                                if self.DEBUG:
                                    print("in theory the candleappstore addon has been moved into place at: ", str(target_dir))
                                run_command('sleep 1; sudo systemctl restart webthings-gateway.service')
                                return True
                            else:
                                if self.DEBUG:
                                    print("was unable to delete the old version of candleappstore")
                        else:
                            if self.DEBUG:
                                print("running package.sh to create cutting edge candleappstore seems to have failed")
                            os.system('rm -rf /tmp/candleappstore')
                    else:
                        if self.DEBUG:
                            print("GIT download of candleappstore seems to have failed")
            if os.path.isdir('/tmp/candleappstore'):
                os.system('rm -rf /tmp/candleappstore')
                    
            if self.DEBUG:
                print("reinstall_app_store failed")
                
        except Exception as ex:
            print("Caught error in reinstall_app_store: " + str(ex))
            
        return False
    
    
    
    
    
                    

    #               
    # Audio - Pipewire
    #
    
    def check_pipewire(self):
        if self.DEBUG:
            print("in check_pipewire")
        self.pipewire_data = {'sinks':{},'sources':{},'default_audio_sink_name':None,'default_audio_sink_nice_name':None,'default_audio_sink_id':None,'default_audio_source_name':None,'default_audio_source_nice_name':None,'default_audio_source_id':None}
        self.pipewire_enabled = False
        #print("\n\n\n\n\nwhoami? " + str(run_command('whoami')))
        pipewire_test = run_command('ps aux | grep pipewire')
        #pipewire_test = subprocess.check_output(['amixer','info'])
        
        if self.DEBUG:
            print("pipewire_test: " + str(pipewire_test))
        if pipewire_test != None and 'bin/pipewire' in pipewire_test.lower():
            if self.DEBUG:
                print("pipewire is enabled")
            self.pipewire_enabled = True
            self.pipewire_data = get_pipewire_audio_controls(self.DEBUG) # True = debug    
            if self.DEBUG:
                print("pipewire data: ", json.dumps(self.pipewire_data,indent=2))
        else:
            if self.DEBUG:
                print("WARNING, pipewire seems disabled")
        return self.pipewire_data
                    
                    
    def test_speakers(self):
        if self.DEBUG:
            print("In test_speakers")
            print("pw-dump: ", str(run_command('strace -e connect pw-dump >/dev/null ')))
        # strace -e connect pw-dump >/dev/null    
        # printenv | grep -E 'PULSE|DBUS'
        #self.send_pairing_prompt("Playing test audio now")
        if self.pipewire_enabled and os.path.isfile(str(self.audio_test1_path)):
            if self.audio_test_index == 0:
                run_command('speaker-test -c1 -twav -l1')
                self.audio_test_index += 1
            elif self.audio_test_index == 1:
                run_command('pw-play ' + str(self.audio_test1_path))
                self.audio_test_index += 1
            elif self.audio_test_index == 2:
                run_command('pw-play ' + str(self.audio_test2_path))
                self.audio_test_index = 0
            
            #if self.DEBUG:
            #if self.DEBUG and os.path.isfile(str(self.audio_test2_path)):
            #    time.sleep(1)
            #    print("playing test2.wav")
            #    os.system('dbus-run-session pw-play ' + str(self.audio_test2_path))
        else:
            run_command('speaker-test -c1 -twav -l1')
        #time.sleep(1)
        #run_command('sudo speaker-test -c1 -twav -l1')
        #time.sleep(1)
        #os.system('speaker-test -c2 -twav -l1')
        #os.system('speaker-test -c4 -twav -l1')
        #os.system('speaker-test -t sine -c 2 --nloops 1')
        #self.send_pairing_prompt("Did you hear audio?")
        return True
        
        
    def test_microphone(self):
        if self.DEBUG:
            print("In test_speakers")
        if self.busy_testing_microphone == True:
           # self.send_pairing_prompt("Already testing microphone")
            return False
        if os.path.isfile('/tmp/test.wav'):
            os.system('rm /tmp/test.wav')
        self.busy_testing_microphone = True
        #self.send_pairing_prompt("Recording 5 seconds...")
        run_command('timeout 5s pw-cat -r /tmp/test.wav')
        #self.send_pairing_prompt("Playing the recording...")
        run_command('pw-play /tmp/test.wav')
        #self.send_pairing_prompt("Did you hear the recording?")
        run_command('rm /tmp/test.wav')
        self.busy_testing_microphone = False
        return True
    
    

    # Not currently used
    def update_config_txt(self):
        if self.DEBUG:
            print("in update_config_txt")
        try:
            if os.path.isfile(self.config_txt_path):
                
                if not os.path.isfile(self.config_txt_backup_path):
                    os.system('sudo cp ' + str(self.config_txt_path) + ' ' + str(self.config_txt_backup_path))
                
                new_config_txt = "\n\n#POWER_SETTINGS_START\n"
                
                if 'config_txt_lines' in self.persistent_data and len(self.persistent_data['config_txt_lines'].keys()):
                    for config_origin in list(self.persistent_data['config_txt_lines'].keys()):
                        if self.DEBUG:
                            print("config_origin: ", config_origin)
                        new_config_txt += '\n#' + str(config_origin)
                        for line in self.persistent_data['config_txt_lines'][config_origin]:
                            new_config_txt = new_config_txt + '\n' + str(line)
                        #print("updated new_config_txt: ", new_config_txt)
            
                if new_config_txt:
                    new_config_txt += '\n\n\n'
                    contents = run_safe_command('cat ' + str(self.config_txt_path))
                    
                    if self.DEBUG:
                        print("--------------------\n\n\ncontents: \n" + str(contents) + "\n\n\n-------------------------")
                    
                    if isinstance(contents,str):
                        # Remove the previous section that this addon wrote (if any), then append the new one
                        if '#POWER_SETTINGS_START' in contents:
                            contents = contents.split('#POWER_SETTINGS_START')[0]
                        contents = contents.rstrip()
            
                        contents = contents + new_config_txt
                        if self.DEBUG:
                            print("writing new config.txt: \n++++++++++++++++++++++++\n\n\n" + str(contents) + "\n\n\n++++++++++++++++++++++++")
                        
                        # Write via a temporary file, so that quotes or backslashes in config.txt can't break a shell command
                        temp_config_txt_path = '/tmp/power_settings_new_config.txt'
                        with open(temp_config_txt_path, 'w') as f:
                            f.write(contents)
                        os.system('sudo cp ' + str(temp_config_txt_path) + ' ' + str(self.config_txt_path))
            
                        return True
        
            if self.DEBUG:
                print("\nWARNING, update_config_txt did not update config.txt")
            
        except Exception as ex:
            print("caught error in update_config_txt: ", ex);
        
        if self.DEBUG:
            print("in update_config_txt.  self.persistent_data['config_txt_lines']: \n", json.dumps(self.persistent_data['config_txt_lines'],indent=2))
            
        
        return False
        
        power_settings_indicator = """# DO NOT PLACE ANYTHING BELOW POWER_SETTINGS_START LINE, IT MAY BE REMOVED BY THE POWER SETTINGS ADDON
        
        #POWER_SETTINGS_START
        
        """
        
        
        """
        #dtparam=pwr_led_activelow=off
        #dtparam=act_led_trigger=none
        #dtparam=act_led_activelow=off
        #dtparam=eth_led0=14
        #dtparam=eth_led1=14
        """
        
        
        
    def save_persistent_data(self):
        if self.DEBUG:
            print("Saving to persistence data store")
        try:
            json.dump( self.persistent_data, open( self.persistence_file_path, 'w+' ) ,indent=4)
            self.persistent_changed = False
            return True
        except Exception as ex:
            if self.DEBUG:
                print("Error: could not store data in persistent store: " + str(ex) )
        return False



    def unload(self):
        if self.DEBUG:
            print("Shutting down power settings adapter")
        self.running = False
        os.system('sudo timedatectl set-ntp on') # If add-on is removed or disabled, re-enable network time protocol.
        if os.path.islink(self.backup_download_dir):
            if self.DEBUG:
                print("removing backup download symlink")
            os.system('unlink ' + self.backup_download_dir) # remove symlink, so the backup files can not longer be downloaded

