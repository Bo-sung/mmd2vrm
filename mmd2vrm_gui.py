#!/usr/bin/env python3
"""Small Tk interface for editing per-model VRM material and bone mappings."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk


ROOT = Path(__file__).resolve().parent
CONVERTER = ROOT / "mmd2vrm.py"


class ConverterWindow(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title("MMD to VRM")
        self.geometry("1050x720")
        self.model = tk.StringVar()
        self.output = tk.StringVar()
        self.config_path = tk.StringVar()
        self.status = tk.StringVar(value="PMX, VRM 출력 위치와 모델 설정을 선택하세요.")
        self.config = None
        self.material_rows = {}
        self._build()

    def _build(self):
        top = ttk.Frame(self, padding=10)
        top.pack(fill="x")
        self._file_row(top, 0, "PMX / PMD", self.model, self._browse_model)
        self._file_row(top, 1, "VRM 출력", self.output, self._browse_output)
        self._file_row(top, 2, "모델 설정 JSON", self.config_path, self._browse_config)
        actions = ttk.Frame(top)
        actions.grid(row=3, column=1, sticky="w", pady=(8, 0))
        ttk.Button(actions, text="재질·본 불러오기", command=self.inspect).pack(side="left", padx=(0, 8))
        ttk.Button(actions, text="설정 저장", command=self.save_config).pack(side="left", padx=(0, 8))
        ttk.Button(actions, text="VRM 변환", command=self.convert).pack(side="left")

        panes = ttk.Panedwindow(self, orient="horizontal")
        panes.pack(fill="both", expand=True, padx=10, pady=4)
        mats = ttk.LabelFrame(panes, text="재질 렌더링 모드", padding=6)
        bones = ttk.LabelFrame(panes, text="VRM Humanoid 본 매핑", padding=6)
        panes.add(mats, weight=1)
        panes.add(bones, weight=1)
        self.materials = ttk.Treeview(mats, columns=("mode",), show="headings", selectmode="browse")
        self.materials.heading("mode", text="재질 이름 / 모드")
        self.materials.column("mode", width=440, anchor="w")
        self.materials.pack(fill="both", expand=True)
        self.materials.bind("<Double-1>", self._cycle_alpha)
        self.bones = ttk.Treeview(bones, columns=("role", "node"), show="headings", selectmode="browse")
        self.bones.heading("role", text="VRM Humanoid")
        self.bones.heading("node", text="PMX 본 이름 (더블클릭 편집)")
        self.bones.column("role", width=145, anchor="w")
        self.bones.column("node", width=300, anchor="w")
        self.bones.pack(fill="both", expand=True)
        self.bones.bind("<Double-1>", self._edit_bone)
        ttk.Label(self, textvariable=self.status, anchor="w", padding=(10, 8)).pack(fill="x")

    def _file_row(self, parent, row, label, variable, command):
        ttk.Label(parent, text=label, width=16).grid(row=row, column=0, sticky="w", pady=3)
        ttk.Entry(parent, textvariable=variable).grid(row=row, column=1, sticky="ew", padx=6, pady=3)
        ttk.Button(parent, text="찾기", command=command).grid(row=row, column=2, sticky="e", pady=3)
        parent.columnconfigure(1, weight=1)

    def _browse_model(self):
        value = filedialog.askopenfilename(filetypes=[("MMD model", "*.pmx *.pmd"), ("All files", "*.*")])
        if value:
            self.model.set(value)
            self.output.set(str(Path(value).with_suffix(".vrm")))
            if not self.config_path.get():
                self.config_path.set(str(ROOT / "config.example.json"))

    def _browse_output(self):
        value = filedialog.asksaveasfilename(defaultextension=".vrm", filetypes=[("VRM", "*.vrm")])
        if value:
            self.output.set(value)

    def _browse_config(self):
        value = filedialog.askopenfilename(filetypes=[("JSON", "*.json")])
        if value:
            self.config_path.set(value)

    def inspect(self):
        try:
            model = Path(self.model.get())
            self.config = json.loads(Path(self.config_path.get()).read_text(encoding="utf-8"))
            with tempfile.TemporaryDirectory(prefix="mmd2vrm-ui-") as folder:
                inventory = Path(folder) / "inventory.json"
                subprocess.run([sys.executable, str(CONVERTER), "inspect", str(model), "--output", str(inventory)],
                               check=True, cwd=ROOT, capture_output=True, text=True)
                data = json.loads(inventory.read_text(encoding="utf-8"))
            self._show_materials(data.get("materials", []))
            self._show_bones(data.get("armatures", []))
            self.status.set(f"재질 {len(self.material_rows)}개와 본 매핑을 불러왔습니다. 행을 더블클릭해 편집하세요.")
        except Exception as exc:
            messagebox.showerror("불러오기 실패", str(exc))

    def _show_materials(self, materials):
        self.materials.delete(*self.materials.get_children())
        self.material_rows.clear()
        overrides = self.config.get("material_alpha_overrides", {})
        for material in materials:
            name = material["name"]
            mode = overrides.get(name, "자동")
            if isinstance(mode, dict):
                mode = mode.get("mode", "자동")
            item = self.materials.insert("", "end", values=(f"{name}    [{mode}]",))
            self.material_rows[item] = name

    def _show_bones(self, armatures):
        self.bones.delete(*self.bones.get_children())
        mapping = self.config.setdefault("vrm", {}).setdefault("human_bones", {})
        for role, name in mapping.items():
            self.bones.insert("", "end", iid=role, values=(role, name))

    def _cycle_alpha(self, event):
        item = self.materials.identify_row(event.y)
        if not item:
            return
        values = list(self.materials.item(item, "values"))
        name = self.material_rows[item]
        mode = values[0].rsplit("[", 1)[-1].rstrip("]")
        choices = ["자동", "OPAQUE", "MASK", "BLEND"]
        next_mode = choices[(choices.index(mode) + 1) % len(choices)] if mode in choices else "자동"
        values[0] = f"{name}    [{next_mode}]"
        self.materials.item(item, values=values)

    def _edit_bone(self, event):
        item = self.bones.identify_row(event.y)
        column = self.bones.identify_column(event.x)
        if not item or column != "#2":
            return
        box = self.bones.bbox(item, column)
        if not box:
            return
        entry = ttk.Entry(self.bones)
        entry.place(x=box[0], y=box[1], width=box[2], height=box[3])
        entry.insert(0, self.bones.item(item, "values")[1])
        entry.focus_set()

        def finish(_event=None):
            self.bones.set(item, "node", entry.get())
            entry.destroy()

        entry.bind("<Return>", finish)
        entry.bind("<FocusOut>", finish)

    def save_config(self):
        try:
            config_path = Path(self.config_path.get())
            if self.config is None:
                self.config = json.loads(config_path.read_text(encoding="utf-8"))
            overrides = {}
            for item, name in self.material_rows.items():
                label = self.materials.item(item, "values")[0]
                mode = label.rsplit("[", 1)[-1].rstrip("]")
                if mode != "자동":
                    overrides[name] = {"mode": mode, "cutoff": 0.5} if mode == "MASK" else mode
            self.config["material_alpha_overrides"] = overrides
            mapping = self.config.setdefault("vrm", {}).setdefault("human_bones", {})
            for role in self.bones.get_children():
                mapping[role] = self.bones.set(role, "node")
            config_path.write_text(json.dumps(self.config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            self.status.set("모델 설정을 저장했습니다.")
        except Exception as exc:
            messagebox.showerror("저장 실패", str(exc))

    def convert(self):
        try:
            self.save_config()
            subprocess.run([sys.executable, str(CONVERTER), "convert", self.model.get(), self.output.get(),
                            "--config", self.config_path.get()], check=True, cwd=ROOT)
            self.status.set(f"VRM 생성 완료: {self.output.get()}")
            messagebox.showinfo("변환 완료", self.output.get())
        except Exception as exc:
            self.status.set("변환에 실패했습니다.")
            messagebox.showerror("변환 실패", str(exc))


if __name__ == "__main__":
    ConverterWindow().mainloop()
