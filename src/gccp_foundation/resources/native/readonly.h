#include <QTreeView>
#include <QTabBar>
#include <QAbstractButton>
#include <QLabel>
#include <QMetaProperty>
#include <QMetaMethod>
static bool nativeOperation(const QJsonObject &req,QJsonObject &out,QString &error){
    auto op=req["operation"].toString();
    if(op!="inspect" && op!="read.navigate"){error="readonly_operation_denied";return false;}
    if(QApplication::activeModalWidget() || QApplication::activePopupWidget()){
        error="readonly_dialog_active";return false;
    }
    if(op=="read.navigate"){
        auto target=req["expected_target"].toObject();auto path=target["unit_path"].toArray();
        auto tab=target["tab"].toString();auto ribbonTitle=target["ribbon"].toString();
        if(!ribbonTitle.isEmpty()){
            if(!path.isEmpty() || !tab.isEmpty()){error="one_navigation_target_required";return false;}
            auto mod=GetModuleHandleW(L"qtnribbon3.dll");WCHAR fileName[32768];
            if(!mod || !GetModuleFileNameW(mod,fileName,32768)){error="ribbon_module_missing";return false;}
            QFile file(QString::fromWCharArray(fileName));
            if(!file.open(QIODevice::ReadOnly) || QCryptographicHash::hash(file.readAll(),QCryptographicHash::Sha256).toHex()
                != "8eea7dab93f97b7be6a63003a5005849263d76c7330e2199c8c0fe011e595f8b"){
                error="ribbon_version_unverified";return false;
            }
            auto count=reinterpret_cast<int(__fastcall*)(const void*)>(GetProcAddress(mod,"?getPageCount@RibbonBar@Qtitan@@QEBAHXZ"));
            auto page=reinterpret_cast<QWidget*(__fastcall*)(const void*,int)>(GetProcAddress(mod,"?getPage@RibbonBar@Qtitan@@QEBAPEAVRibbonPage@2@H@Z"));
            if(!count || !page){error="ribbon_getters_missing";return false;}
            QWidget *bar=nullptr;int index=-1,matches=0;
            for(auto w:QApplication::allWidgets())if(w->isVisible() && QString::fromLatin1(w->metaObject()->className())=="Qtitan::RibbonBar"){
                int n=count(w);if(n<0 || n>30){error="ribbon_page_bound";return false;}
                for(int i=0;i<n;++i){auto p=page(w,i);if(p && p->property("title").toString()==ribbonTitle){bar=w;index=i;++matches;}}
            }
            if(matches!=1){error="ribbon_title_not_unique";return false;}
            if(!QMetaObject::invokeMethod(bar,"setCurrentPage",Qt::DirectConnection,Q_ARG(int,index))
                || bar->property("currentIndexPage").toInt()!=index){error="ribbon_navigation_unverified";return false;}
            out["selected_ribbon"]=ribbonTitle;out["application_selection_changed"]=true;return true;
        }
        if((path.isEmpty() && tab.isEmpty()) || (!path.isEmpty() && !tab.isEmpty())){
            error="one_navigation_target_required";return false;
        }
        if(!path.isEmpty()){
            QTreeView *chosen=nullptr;QModelIndex selected;int matches=0;
            for(auto w:QApplication::allWidgets()){
                auto tree=qobject_cast<QTreeView*>(w);
                if(!tree || !tree->isVisible() || !tree->model())continue;
                auto m=tree->model();QModelIndex parent;bool found=true;
                for(auto name:path){
                    int count=0;QModelIndex next;
                    if(m->rowCount(parent)>500){found=false;break;}
                    for(int r=0;r<m->rowCount(parent);++r){auto i=m->index(r,0,parent);
                        if(i.data().toString()==name.toString()){++count;next=i;}}
                    if(count!=1){found=false;break;}parent=next;
                }
                if(found){++matches;chosen=tree;selected=parent;}
            }
            if(matches!=1){error="readonly_tree_path_not_unique";return false;}
            if(!(selected.flags() & Qt::ItemIsSelectable)){error="readonly_tree_not_selectable";return false;}
            chosen->setCurrentIndex(selected);
            if(!QMetaObject::invokeMethod(chosen,"clicked",Qt::DirectConnection,Q_ARG(QModelIndex,selected))
               || chosen->currentIndex()!=selected){error="readonly_tree_navigation_unverified";return false;}
            out["selected_path"]=path;
        }else{
            QTabBar *chosen=nullptr;int index=-1,matches=0;
            for(auto w:QApplication::allWidgets())if(auto bar=qobject_cast<QTabBar*>(w)){
                if(!bar->isVisible())continue;
                for(int i=0;i<bar->count();++i)if(bar->tabText(i)==tab && bar->isTabEnabled(i)){
                    chosen=bar;index=i;++matches;
                }
            }
            if(matches!=1){error="readonly_tab_not_unique_or_unavailable";return false;}
            chosen->setCurrentIndex(index);
            if(chosen->currentIndex()!=index){error="readonly_tab_navigation_unverified";return false;}
            out["selected_tab"]=tab;
        }
        out["application_selection_changed"]=true;
        const bool compareView=target["compare_view"].toBool();
        if(!compareView && (path.isEmpty() || !target["compare_budget"].toBool()))return true;
        if(QApplication::activeModalWidget() || QApplication::activePopupWidget()){
            error="readonly_dialog_active";return false;
        }
        if(compareView)out["estimate_snapshot"]=true;
        else out["unit_budget_snapshot"]=true;
    }
    QJsonArray tabs,trees,labels,buttons,actions,widgets,ribbon;QSet<QAction*> seenActions;
    for(auto w:QApplication::allWidgets()){
        if(QString::fromLatin1(w->metaObject()->className()).startsWith("Qtitan::Ribbon")){
            QJsonArray properties,methods;auto mo=w->metaObject();
            for(int i=mo->propertyOffset();i<mo->propertyCount();++i){auto p=mo->property(i);
                properties.append(QJsonObject{{"name",p.name()},{"value",p.read(w).toString()},{"writable",p.isWritable()}});}
            for(int i=mo->methodOffset();i<mo->methodCount();++i)methods.append(QString::fromLatin1(mo->method(i).methodSignature()));
            ribbon.append(QJsonObject{{"class",mo->className()},{"object",w->objectName()},{"properties",properties},{"methods",methods}});
        }
        if(!w->isVisible())continue;
        widgets.append(QJsonObject{{"class",w->metaObject()->className()},{"name",w->objectName()},
            {"text",w->property("text").toString()},{"title",w->property("title").toString()}});
        for(auto action:w->actions())if(!seenActions.contains(action)){
            seenActions.insert(action);actions.append(QJsonObject{{"text",action->text()},
                {"name",action->objectName()},{"owner_class",w->metaObject()->className()},
                {"enabled",action->isEnabled()}});
        }
        if(auto bar=qobject_cast<QTabBar*>(w))for(int i=0;i<bar->count();++i)
            tabs.append(QJsonObject{{"text",bar->tabText(i)},{"enabled",bar->isTabEnabled(i)},{"current",i==bar->currentIndex()}});
        if(auto label=qobject_cast<QLabel*>(w))if(!label->text().isEmpty())labels.append(label->text());
        if(auto button=qobject_cast<QAbstractButton*>(w))if(!button->text().isEmpty())buttons.append(button->text());
        if(auto tree=qobject_cast<QTreeView*>(w)){
            auto m=tree->model();if(!m || m->thread()!=qApp->thread())continue;
            QJsonArray rows;bool complete=true;
            std::function<void(QModelIndex,QJsonArray,int)> walk=[&](QModelIndex p,QJsonArray path,int depth){
                if(depth>15 || m->rowCount(p)>500){complete=false;return;}
                for(int r=0;r<m->rowCount(p);++r){
                    if(rows.size()>=500){complete=false;return;}
                    auto i=m->index(r,0,p);auto child=path;child.append(i.data().toString());
                    rows.append(QJsonObject{{"path",child},{"current",tree->currentIndex()==i}});
                    if(m->hasChildren(i))walk(i,child,depth+1);
                }
            };walk({},QJsonArray(),0);
            trees.append(QJsonObject{{"rows",rows},{"complete",complete}});
        }
    }
    out["navigation_inventory"]=QJsonObject{{"tabs",tabs},{"trees",trees},{"labels",labels},{"buttons",buttons},{"actions",actions},{"widgets",widgets},{"ribbon",ribbon}};
    return true;
}
