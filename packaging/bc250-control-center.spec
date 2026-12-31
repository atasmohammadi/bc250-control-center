Name:           bc250-control-center
Version:        1.0.0
Release:        1%{?dist}
Summary:        All-in-one GTK4/Libadwaita tuner, provisioner, benchmark & telemetry suite for AMD BC-250
License:        MIT
URL:            https://github.com/atasmohammadi/bc250-control-center
Source0:        %{name}-%{version}.tar.gz
BuildArch:      noarch

Requires:       python3 >= 3.9
Requires:       polkit
%if 0%{?suse_version}
Requires:       python3-gobject
Requires:       python3-gobject-Gdk
Requires:       python3-gobject-cairo
Requires:       python3-cairo
Requires:       typelib-1_0-Gtk-4_0
Requires:       typelib-1_0-Adw-1
Recommends:     typelib-1_0-GtkLayerShell-0_1
%else
Requires:       python3-gobject
Requires:       python3-cairo
Requires:       gtk4
Requires:       libadwaita
Recommends:     gtk-layer-shell
%endif

%description
BC-250 Control Center provides interactive voltage/frequency and fan curve
editors, CPU SMU overclocking/undervolting, cold-boot 8-core CPU unlock,
40-CU GPU WGP matrix management, built-in benchmarks and stress tests with
thermal/voltage watchdogs, SQLite tuning logs, and one-click fresh-install
service provisioning for AMD BC-250 (Cyan Skillfish) Linux systems.

%prep
%autosetup

%build
# Pure Python application; bytecode is compiled in %install

%install
mkdir -p %{buildroot}%{_datadir}/%{name} %{buildroot}%{_bindir}
cp -r bc250_cc scripts assets %{buildroot}%{_datadir}/%{name}/
find %{buildroot}%{_datadir}/%{name} -name '__pycache__' -exec rm -rf {} +
chmod -R u=rwX,go=rX %{buildroot}%{_datadir}/%{name}
chmod 755 %{buildroot}%{_datadir}/%{name}/scripts/*
python3 -m compileall -q %{buildroot}%{_datadir}/%{name}/bc250_cc

# Non-symlink direct launchers so pkexec realpath() matches Polkit policy exactly
cat > %{buildroot}%{_bindir}/bc250-control-center <<'EOF'
#!/usr/bin/python3
import sys
sys.path.insert(0, "%{_datadir}/%{name}")
from bc250_cc.ui.app import main
if __name__ == "__main__":
    raise SystemExit(main())
EOF
chmod 755 %{buildroot}%{_bindir}/bc250-control-center

cat > %{buildroot}%{_bindir}/bc250-cc-helper <<'EOF'
#!/usr/bin/python3 -B
import sys
sys.path.insert(0, "%{_datadir}/%{name}")
from bc250_cc.helper import main
if __name__ == "__main__":
    raise SystemExit(main())
EOF
chmod 755 %{buildroot}%{_bindir}/bc250-cc-helper

mkdir -p %{buildroot}%{_datadir}/applications
sed 's|^Exec=.*|Exec=%{_bindir}/bc250-control-center|' assets/bc250-control-center.desktop \
    > %{buildroot}%{_datadir}/applications/io.github.bc250.ControlCenter.desktop
chmod 644 %{buildroot}%{_datadir}/applications/io.github.bc250.ControlCenter.desktop

install -Dm644 assets/bc250-control-center.svg \
    %{buildroot}%{_datadir}/icons/hicolor/scalable/apps/bc250-control-center.svg

mkdir -p %{buildroot}%{_datadir}/polkit-1/actions
sed 's|/usr/local/bin/bc250-cc-helper|%{_bindir}/bc250-cc-helper|' assets/io.github.bc250.controlcenter.policy \
    > %{buildroot}%{_datadir}/polkit-1/actions/io.github.bc250.controlcenter.policy
chmod 644 %{buildroot}%{_datadir}/polkit-1/actions/io.github.bc250.controlcenter.policy

%files
%license LICENSE
%doc README.md
%{_bindir}/bc250-control-center
%{_bindir}/bc250-cc-helper
%{_datadir}/%{name}
%{_datadir}/applications/io.github.bc250.ControlCenter.desktop
%{_datadir}/icons/hicolor/scalable/apps/bc250-control-center.svg
%{_datadir}/polkit-1/actions/io.github.bc250.controlcenter.policy

%changelog
* Thu Dec 31 2026 BC-250 Community <bc250-community@users.noreply.github.com> - 1.0.0-1
- Initial release of BC-250 Control Center
