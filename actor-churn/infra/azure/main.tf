terraform {
  required_version = "~> 1.16"
  required_providers {
    azurerm = {
      source  = "hashicorp/azurerm"
      version = "4.52.0"
    }
  }
}

provider "azurerm" {
  features {}
}

variable "location" {
  type = string
}

variable "name" {
  type = string
}

variable "storage_account_name" {
  type = string
}

variable "admin_ssh_public_key" {
  type = string
}

variable "zone" {
  type = string
}

variable "ubuntu_image_version" {
  type        = string
  description = "Exact Ubuntu 24.04 image version shared by all compared platforms."
}

variable "subject_nodes" {
  type = number
  validation {
    condition     = contains([6, 12, 24], var.subject_nodes)
    error_message = "Use one of the matched 6, 12 or 24 subject-node tiers."
  }
}

variable "s3_endpoint" {
  type        = string
  default     = null
  description = "Private MinIO endpoint shared by the compared subjects in the S3 arm."
}

locals {
  workload = jsondecode(file("${path.module}/../../schedule.json"))
  nodes = merge(
    { for i in range(var.subject_nodes) : format("subject-%02d", i) => { role = "subject", size = "Standard_D16as_v7" } },
    { for i in range(var.subject_nodes / 6) : format("loadgen-%02d", i) => { role = "loadgen", size = "Standard_D8as_v7" } }
  )
  subjects = { for key, node in local.nodes : key => node if node.role == "subject" }
}

resource "azurerm_resource_group" "bench" {
  name     = var.name
  location = var.location
}

resource "azurerm_virtual_network" "bench" {
  name                = var.name
  resource_group_name = azurerm_resource_group.bench.name
  location            = azurerm_resource_group.bench.location
  address_space       = ["10.88.0.0/16"]
}

resource "azurerm_subnet" "bench" {
  name                 = "bench"
  resource_group_name  = azurerm_resource_group.bench.name
  virtual_network_name = azurerm_virtual_network.bench.name
  address_prefixes     = ["10.88.0.0/24"]
  service_endpoints    = ["Microsoft.Storage"]
}

resource "azurerm_network_interface" "bench" {
  for_each            = local.nodes
  name                = "${var.name}-${each.key}"
  resource_group_name = azurerm_resource_group.bench.name
  location            = azurerm_resource_group.bench.location

  ip_configuration {
    name                          = "private"
    subnet_id                     = azurerm_subnet.bench.id
    private_ip_address_allocation = "Dynamic"
  }
}

resource "azurerm_linux_virtual_machine" "bench" {
  for_each              = local.nodes
  name                  = "${var.name}-${each.key}"
  resource_group_name   = azurerm_resource_group.bench.name
  location              = azurerm_resource_group.bench.location
  zone                  = var.zone
  size                  = each.value.size
  admin_username        = "bench"
  network_interface_ids = [azurerm_network_interface.bench[each.key].id]

  admin_ssh_key {
    username   = "bench"
    public_key = var.admin_ssh_public_key
  }

  os_disk {
    caching              = "ReadWrite"
    storage_account_type = "Premium_LRS"
  }

  source_image_reference {
    publisher = "Canonical"
    offer     = "ubuntu-24_04-lts"
    sku       = "server"
    version   = var.ubuntu_image_version
  }
}

resource "azurerm_managed_disk" "data" {
  for_each             = local.subjects
  name                 = "${var.name}-${each.key}-data"
  resource_group_name  = azurerm_resource_group.bench.name
  location             = azurerm_resource_group.bench.location
  zone                 = var.zone
  storage_account_type = "PremiumV2_LRS"
  create_option        = "Empty"
  disk_size_gb         = 1024
  disk_iops_read_write = 3000
  disk_mbps_read_write = 125
}

resource "azurerm_virtual_machine_data_disk_attachment" "data" {
  for_each           = local.subjects
  managed_disk_id    = azurerm_managed_disk.data[each.key].id
  virtual_machine_id = azurerm_linux_virtual_machine.bench[each.key].id
  lun                = 0
  caching            = "None"
}

resource "azurerm_storage_account" "blob" {
  name                            = var.storage_account_name
  resource_group_name             = azurerm_resource_group.bench.name
  location                        = azurerm_resource_group.bench.location
  account_tier                    = "Standard"
  account_replication_type        = "LRS"
  allow_nested_items_to_be_public = false

  network_rules {
    default_action             = "Deny"
    virtual_network_subnet_ids = [azurerm_subnet.bench.id]
  }
}

output "topology" {
  value = {
    name          = "terraform-azure"
    workload      = local.workload.workload
    actor_levels  = local.workload.azure_levels[tostring(var.subject_nodes)]
    subject_nodes = { for key in keys(local.subjects) : key => azurerm_network_interface.bench[key].private_ip_address }
    loadgen_nodes = { for key, node in local.nodes : key => azurerm_network_interface.bench[key].private_ip_address if node.role == "loadgen" }
    blob_endpoint = azurerm_storage_account.blob.primary_blob_endpoint
    s3_endpoint   = var.s3_endpoint
    data_disk_lun = 0
  }
}
