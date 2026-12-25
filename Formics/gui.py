"""Console-free entry point for the HADS desktop tools. Windows shortcuts run it with pythonw.exe,
so no terminal window opens. Usage: gui.py monitor [project]|settings|key|new|graph FOLDER|graph.json [title]"""
import sys
from pathlib import Path
sys.path.insert(0,str(Path(__file__).resolve().parent))


def default_project():
    from hads.store import HOME
    HOME.mkdir(parents=True,exist_ok=True)
    candidates=[f for f in Path(HOME).iterdir() if (f/'ledger.sqlite').is_file() and not f.name.startswith('_')]
    claude=[f for f in candidates if (f/'claude.json').is_file()] or candidates
    import json
    def available(folder):
        try:
            repo=Path(json.loads((folder/'claude.json').read_text(encoding='utf8'))['repo'])
            return repo.is_absolute() and (repo/'.git').is_dir()
        except (OSError,ValueError,KeyError,TypeError):
            return False
    newest=max([p for p in claude if available(p)] or claude,key=lambda f:(f/'ledger.sqlite').stat().st_mtime,default=None)
    return newest.name if newest else 'hads-local'


if __name__=='__main__':
    tool=sys.argv[1] if len(sys.argv)>1 else 'monitor'
    chosen=sys.argv[2] if len(sys.argv)>2 else None   # optional project key: gui.py monitor formics-blank
    from hads import dpi
    dpi.enable()  # Sharp text on high-DPI screens. Must precede the first Tk window.
    if tool=='monitor':
        from hads.store import HOME
        from hads.monitor import launch
        launch(HOME,chosen if chosen and (HOME/chosen/'ledger.sqlite').is_file() else default_project())
    elif tool=='settings':
        from hads.store import HOME
        from hads.monitor import launch
        launch(HOME,default_project(),page='Settings')
    elif tool=='graph':
        from hads.codegraph_ui import window
        root,_=window(chosen or '.',' '.join(sys.argv[3:]))
        root.deiconify()
        root.mainloop()
    elif tool=='key':
        import go_settings
        go_settings.main()
    elif tool=='new':
        from hads import project_hub_ui
        import formics
        project_hub_ui.start_picker(home=None,on_open=lambda rec:formics.monitor(rec['name'],home=rec['home']))
    else:
        raise SystemExit('Unknown tool')
