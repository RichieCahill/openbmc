// SPDX-License-Identifier: Apache-2.0
#pragma once

#include "app.hpp"
#include "async_resp.hpp"
#include "bmcweb_config.h"
#include "error_messages.hpp"
#include "http_request.hpp"
#include "io_context_singleton.hpp"
#include "query.hpp"
#include "registries/privilege_registry.hpp"
#include "utils/json_utils.hpp"

#include <boost/beast/http/status.hpp>
#include <boost/beast/http/verb.hpp>
#include <boost/process/v2/default_launcher.hpp>
#include <boost/process/v2/execute.hpp>
#include <boost/system/error_code.hpp>
#include <boost/url/format.hpp>
#include <nlohmann/json.hpp>

#include <filesystem>
#include <functional>
#include <memory>
#include <string>
#include <string_view>
#include <system_error>
#include <utility>
#include <vector>

namespace redfish::epycd8
{

inline void describe(nlohmann::json& manager, const std::string& id)
{
    for (std::string_view name : {"EPYCD8.AcknowledgeThermalTrip",
                                  "EPYCD8.ApproveBootloader",
                                  "EPYCD8.CancelUpdate"})
    {
        manager["Actions"]["Oem"]["#" + std::string(name)]["target"] =
            boost::urls::format("/redfish/v1/Managers/{}/Actions/Oem/{}", id,
                                name);
    }
    auto& status = manager["Oem"]["EPYCD8"];
    auto flag = [&status](const char* name, const char* path) {
        std::error_code ec;
        const bool present = std::filesystem::exists(path, ec);
        if (!ec)
        {
            status[name] = present;
        }
    };
    flag("ThermalTrip", "/var/lib/obmc/epycd8-thermal/hot");
    flag("ShutdownUnconfirmed", "/run/epycd8-thermal/failed");
    flag("UpdatePending", "/run/initramfs/pending");
}

inline void action(crow::App& app, const crow::Request& req,
                   const std::shared_ptr<bmcweb::AsyncResp>& asyncResp,
                   const std::string& id, const std::string& name)
{
    if (!setUpRedfishRoute(app, req, asyncResp))
    {
        return;
    }
    if (id != BMCWEB_REDFISH_MANAGER_URI_NAME)
    {
        messages::resourceNotFound(asyncResp->res, "Manager", id);
        return;
    }
    std::string exe = "/usr/bin/epycd8-update";
    std::vector<std::string> args;
    if (name == "EPYCD8.ApproveBootloader")
    {
        std::string version;
        std::string digest;
        if (!json_util::readJsonAction(req, asyncResp->res, "Version", version,
                                       "SHA256", digest))
        {
            return;
        }
        // Pass only bounded argument strings. The helper checks the exact
        // release format, installed version and power state under its lock.
        if (version.empty() || version.size() > 32 ||
            version.find_first_not_of("0123456789.") != std::string::npos)
        {
            messages::actionParameterValueFormatError(
                asyncResp->res, version, "Version", name);
            return;
        }
        if (digest.size() != 64 ||
            digest.find_first_not_of("0123456789abcdef") != std::string::npos)
        {
            messages::actionParameterValueFormatError(
                asyncResp->res, digest, "SHA256", name);
            return;
        }
        args = {"approve-uboot", version, digest};
    }
    else if (name == "EPYCD8.AcknowledgeThermalTrip" ||
             name == "EPYCD8.CancelUpdate")
    {
        bool confirm = false;
        if (!json_util::readJsonAction(req, asyncResp->res, "Confirm", confirm))
        {
            return;
        }
        if (!confirm)
        {
            messages::actionParameterValueFormatError(asyncResp->res, confirm,
                                                "Confirm", name);
            return;
        }
        if (name == "EPYCD8.AcknowledgeThermalTrip")
        {
            exe = "/usr/bin/systemctl";
            args = {"start", "epycd8-acknowledge.service"};
        }
        else
        {
            args = {"cancel"};
        }
    }
    else
    {
        messages::resourceNotFound(asyncResp->res, "Action", name);
        return;
    }

    // Never construct a shell command or block the HTTPS event loop.
    boost::system::error_code ec;
    auto proc = boost::process::v2::default_process_launcher{}(
        getIoContext(), ec, exe, args);
    if (ec)
    {
        messages::internalError(asyncResp->res);
        return;
    }
    boost::process::v2::async_execute(
        std::move(proc), [asyncResp](const boost::system::error_code& error,
                                     int exitCode) {
            if (error)
            {
                messages::internalError(asyncResp->res);
            }
            else if (exitCode != 0)
            {
                messages::resourceInUse(asyncResp->res);
                asyncResp->res.result(boost::beast::http::status::conflict);
            }
            else
            {
                asyncResp->res.result(boost::beast::http::status::no_content);
            }
        });
}

inline void requestRoutes(crow::App& app)
{
    BMCWEB_ROUTE(app, "/redfish/v1/Managers/<str>/Actions/Oem/<str>/")
        .privileges(redfish::privileges::privilegeSetConfigureManager)
        .methods(boost::beast::http::verb::post)(
            std::bind_front(action, std::ref(app)));
}

} // namespace redfish::epycd8
