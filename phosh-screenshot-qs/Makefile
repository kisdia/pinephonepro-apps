CC := gcc
CFLAGS := -shared -fPIC -O2 -Wall -Wextra -Werror
# Never link libphosh-0.45.so.0: /usr/libexec/phosh embeds Phosh types statically
# and exports phosh_quick_setting_get_type / phosh_status_icon_get_type directly.
LIBS := \
	/usr/lib/aarch64-linux-gnu/libgtk-3.so.0 \
	/usr/lib/aarch64-linux-gnu/libgio-2.0.so.0 \
	/usr/lib/aarch64-linux-gnu/libgobject-2.0.so.0 \
	/usr/lib/aarch64-linux-gnu/libglib-2.0.so.0

PLUGIN_DIR := $(HOME)/.local/lib/phosh/plugins
TARGET := $(PLUGIN_DIR)/libphosh-plugin-screenshot-quick-setting.so

all: $(TARGET)
	printf "libphosh-plugin-screenshot-quick-setting.so: phosh-quick-setting-widget\n" > $(PLUGIN_DIR)/giomodule.cache

$(TARGET): screenshot-quick-setting.c
	mkdir -p $(PLUGIN_DIR)
	$(CC) $(CFLAGS) $< -o $@ $(LIBS)

clean:
	rm -f $(TARGET) $(PLUGIN_DIR)/giomodule.cache
