# One site of the two-region BGP/BFD lab (infra/envs/dev/azure-two-region): VNet, NSG, two
# Standard static public IPs and one VM whose NIC carries two IP configurations, one per path.
#
# Two paths between the sites = two WireGuard tunnels with distinct endpoints on both ends:
#   path 1: <site>.4 + public IP 1, UDP 51820   path 2: <site>.5 + public IP 2, UDP 51821
# The VM sends path-2 traffic from the secondary address through a fwmark policy route, so the
# tunnels differ in public IPs, private IPs and ports (different 5-tuples). They still share the
# VM, its NIC/host and the Azure inter-region backbone; that is stated in the evidence.
#
# The two Standard static public IPs are allocated by the root and passed in (public_ip_ids),
# because each site's NSG needs the other site's addresses.
#
# Address plan follows nva-azure / network-azure: NVA subnet <space>.1.0/27, router at .1.4.
# The resource group is created outside Terraform with owner/project/ttl tags (so the run's
# reaper can delete it) and is only read here.
locals {
  prefix     = "pathwatch-2r-${var.site}"
  subnet     = cidrsubnet(var.address_space, 11, 8) # 10.x.1.0/27
  private_ip = [cidrhost(local.subnet, 4), cidrhost(local.subnet, 5)]
}

resource "azurerm_virtual_network" "this" {
  name                = "vnet-${local.prefix}"
  resource_group_name = var.resource_group_name
  location            = var.location
  address_space       = [var.address_space]
  tags                = var.tags
}

resource "azurerm_subnet" "nva" {
  name                            = "snet-nva"
  resource_group_name             = var.resource_group_name
  virtual_network_name            = azurerm_virtual_network.this.name
  address_prefixes                = [local.subnet]
  default_outbound_access_enabled = false # egress only through the VM's own public IPs
}

resource "azurerm_network_security_group" "this" {
  name                = "nsg-${local.prefix}"
  resource_group_name = var.resource_group_name
  location            = var.location
  tags                = var.tags

  security_rule {
    name                       = "ssh-from-operator"
    priority                   = 100
    direction                  = "Inbound"
    access                     = "Allow"
    protocol                   = "Tcp"
    source_port_range          = "*"
    destination_port_range     = "22"
    source_address_prefix      = var.operator_cidr
    destination_address_prefix = "*"
  }
  # Each tunnel only from the matching peer endpoint to the matching local address.
  security_rule {
    name                       = "wireguard-path1-from-peer"
    priority                   = 110
    direction                  = "Inbound"
    access                     = "Allow"
    protocol                   = "Udp"
    source_port_range          = "*"
    destination_port_range     = tostring(var.wireguard_ports[0])
    source_address_prefix      = "${var.peer_public_ips[0]}/32"
    destination_address_prefix = local.private_ip[0]
  }
  security_rule {
    name                       = "wireguard-path2-from-peer"
    priority                   = 111
    direction                  = "Inbound"
    access                     = "Allow"
    protocol                   = "Udp"
    source_port_range          = "*"
    destination_port_range     = tostring(var.wireguard_ports[1])
    source_address_prefix      = "${var.peer_public_ips[1]}/32"
    destination_address_prefix = local.private_ip[1]
  }
  # Underlay RTT baseline (ping between the public endpoints).
  security_rule {
    name                       = "icmp-from-peer"
    priority                   = 120
    direction                  = "Inbound"
    access                     = "Allow"
    protocol                   = "Icmp"
    source_port_range          = "*"
    destination_port_range     = "*"
    source_address_prefixes    = [for ip in var.peer_public_ips : "${ip}/32"]
    destination_address_prefix = "*"
  }
  dynamic "security_rule" {
    for_each = length(var.bench_tcp_ports) > 0 ? [1] : []
    content {
      name                       = "bench-from-peer-path1"
      priority                   = 130
      direction                  = "Inbound"
      access                     = "Allow"
      protocol                   = "Tcp"
      source_port_range          = "*"
      destination_port_ranges    = [for p in var.bench_tcp_ports : tostring(p)]
      source_address_prefix      = "${var.peer_public_ips[0]}/32"
      destination_address_prefix = local.private_ip[0]
    }
  }
  # Closes Azure's default AllowVNetInBound / AllowAzureLoadBalancerInBound.
  security_rule {
    name                       = "deny-all-inbound"
    priority                   = 4096
    direction                  = "Inbound"
    access                     = "Deny"
    protocol                   = "*"
    source_port_range          = "*"
    destination_port_range     = "*"
    source_address_prefix      = "*"
    destination_address_prefix = "*"
  }
}

resource "azurerm_subnet_network_security_group_association" "nva" {
  subnet_id                 = azurerm_subnet.nva.id
  network_security_group_id = azurerm_network_security_group.this.id
}

resource "azurerm_network_interface" "this" {
  name                  = "nic-${local.prefix}"
  resource_group_name   = var.resource_group_name
  location              = var.location
  ip_forwarding_enabled = false # tunnels terminate on the VM; nothing is forwarded for others
  tags                  = var.tags

  ip_configuration {
    name                          = "path1"
    primary                       = true
    subnet_id                     = azurerm_subnet.nva.id
    private_ip_address_allocation = "Static"
    private_ip_address            = local.private_ip[0]
    public_ip_address_id          = var.public_ip_ids["1"]
  }
  ip_configuration {
    name                          = "path2"
    primary                       = false
    subnet_id                     = azurerm_subnet.nva.id
    private_ip_address_allocation = "Static"
    private_ip_address            = local.private_ip[1]
    public_ip_address_id          = var.public_ip_ids["2"]
  }
}

resource "azurerm_linux_virtual_machine" "this" {
  name                            = "vm-${local.prefix}"
  resource_group_name             = var.resource_group_name
  location                        = var.location
  size                            = var.vm_size
  admin_username                  = var.admin_username
  disable_password_authentication = true
  network_interface_ids           = [azurerm_network_interface.this.id]
  disk_controller_type            = var.disk_controller_type
  allow_extension_operations      = false
  tags                            = var.tags

  admin_ssh_key {
    username   = var.admin_username
    public_key = var.admin_public_key
  }

  os_disk {
    name                 = "os-${local.prefix}"
    caching              = "ReadWrite"
    storage_account_type = var.os_disk_type
    disk_size_gb         = 30
  }

  source_image_reference {
    publisher = "Canonical"
    offer     = "ubuntu-24_04-lts"
    sku       = var.image_sku
    version   = "latest"
  }
  # No custom_data: packages are installed over SSH with retries (lab/tworegion/vm_setup.sh),
  # so a transient egress failure at first boot cannot leave a half-configured VM marked ready.
}
