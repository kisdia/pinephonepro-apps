CC := gcc
CFLAGS := -shared -fPIC -O2 -Wall -Wextra -Werror
LIBS := \
	/usr/lib/aarch64-linux-gnu/libphosh-0.45.so.0 \
	/usr/lib/aarch64-linux-gnu/libgtk-3.so.0 \
	/usr/lib/aarch64-linux-gnu/libgio-2.0.so.0 \
	/usr/lib/aarch64-linux-gnu/libgobject-2.0.so.0 \
	/usr/lib/aarch64-linux-gnu/libglib-2.0.so.0

PLUGIN_DIR := $(HOME)/.local/lib/phosh/plugins
TARGET := $(PLUGIN_DIR)/libphosh-plugin-screenshot-quick-setting.so

all: $(TARGET)
	/usr/bin/gio-querymodules $(PLUGIN_DIR)

$(TARGET): screenshot-quick-setting.c
	mkdir -p $(PLUGIN_DIR)
	$(CC) $(CFLAGS) $< -o $@ $(LIBS)

clean:
	rm -f $(TARGET) $(PLUGIN_DIR)/giomodule.cache
