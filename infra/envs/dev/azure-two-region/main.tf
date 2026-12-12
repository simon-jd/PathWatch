# Two-region BGP/BFD failover lab: site a and site b, each one small VM with two public
# endpoints, joined by two WireGuard tunnels (path 1 primary, path 2 backup). FRR eBGP + BFD
# run on the VMs; see lab/tworegion/drill_agent.py for the drill and bench/tworegion_nodelay.py for
# the TCP_NODELAY A/B. Both resource groups are created (and tagged) outside Terraform and only
# read here, so deleting the groups is the complete teardown.
#
# Local backend; the state path is passed with -backend-config=path=... and lives outside git.
terraform {
  required_version = ">= 1.11.0"
  required_providers {
    azurerm = { source = "hashicorp/azurerm", version = "~> 4.81" }
  }
  backend "local" {}
}

provider "azurerm" {
  features {}
  subscription_id                 = var.subscription_id
  resource_provider_registrations = "none"
}

data "azurerm_resource_group" "a" {
  name = var.rg_a
}
data "azurerm_resource_group" "b" {
  name = var.rg_b
}

# The four public IPs are allocated here (not inside the modules) so each site's NSG can be
# given the other site's two addresses without a module-to-module dependency loop.
locals {
  tags_a = merge(data.azurerm_resource_group.a.tags, { site = "a", lab = "two-region" })
  tags_b = merge(data.azurerm_resource_group.b.tags, { site = "b", lab = "two-region" })
}

module "site_a" {
  source               = "../../../modules/tworegion-site-azure"
  site                 = "a"
  resource_group_name  = data.azurerm_resource_group.a.name
  location             = data.azurerm_resource_group.a.location
  address_space        = "10.10.0.0/16"
  vm_size              = var.vm_size_a
  disk_controller_type = var.disk_controller_a
  image_sku            = var.image_sku_a
  admin_public_key     = trimspace(file(var.ssh_public_key_path))
  operator_cidr        = var.operator_cidr
  peer_public_ips      = [azurerm_public_ip.peer_b["1"].ip_address, azurerm_public_ip.peer_b["2"].ip_address]
  public_ip_ids        = { for k, v in azurerm_public_ip.peer_a : k => v.id }
  tags                 = local.tags_a
}

module "site_b" {
  source               = "../../../modules/tworegion-site-azure"
  site                 = "b"
  resource_group_name  = data.azurerm_resource_group.b.name
  location             = data.azurerm_resource_group.b.location
  address_space        = "10.20.0.0/16"
  vm_size              = var.vm_size_b
  disk_controller_type = var.disk_controller_b
  image_sku            = var.image_sku_b
  admin_public_key     = trimspace(file(var.ssh_public_key_path))
  operator_cidr        = var.operator_cidr
  peer_public_ips      = [azurerm_public_ip.peer_a["1"].ip_address, azurerm_public_ip.peer_a["2"].ip_address]
  public_ip_ids        = { for k, v in azurerm_public_ip.peer_b : k => v.id }
  bench_tcp_ports      = [18443] # pathwatch-proxy listener for the TCP_NODELAY A/B (h2load on a)
  tags                 = local.tags_b
}

resource "azurerm_public_ip" "peer_a" {
  for_each            = toset(["1", "2"])
  name                = "pip-pathwatch-2r-a-path${each.key}"
  resource_group_name = data.azurerm_resource_group.a.name
  location            = data.azurerm_resource_group.a.location
  allocation_method   = "Static"
  sku                 = "Standard"
  ip_version          = "IPv4"
  tags                = local.tags_a
}

resource "azurerm_public_ip" "peer_b" {
  for_each            = toset(["1", "2"])
  name                = "pip-pathwatch-2r-b-path${each.key}"
  resource_group_name = data.azurerm_resource_group.b.name
  location            = data.azurerm_resource_group.b.location
  allocation_method   = "Static"
  sku                 = "Standard"
  ip_version          = "IPv4"
  tags                = local.tags_b
}
