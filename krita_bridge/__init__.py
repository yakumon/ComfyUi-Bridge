from .krita_bridge import KritaBridgeExtension, KritaBridgeTextDocker, start_server
from krita import Krita, DockWidgetFactory, DockWidgetFactoryBase

instance = Krita.instance()
instance.addExtension(KritaBridgeExtension(instance))

DOCKER_ID = 'krita_bridge_docker'
dock_widget_factory = DockWidgetFactory(
    DOCKER_ID,
    DockWidgetFactoryBase.DockRight,
    KritaBridgeTextDocker
)
instance.addDockWidgetFactory(dock_widget_factory)
